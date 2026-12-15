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

STATE_WORDS = {"off": "꺼짐", "missing": "모델 없음", "idle": "대기", "running": "만드는 중",
               "done": "완료", "stopped": "멈춤", "failed": "오류"}


class EmbedError(RuntimeError):
    """The model or its worker failed; str() says why, in Korean."""


# --- the model --------------------------------------------------------------------------------

def model_dir() -> Path | str | None:
    """The folder of the model, "fake" for the test embedder, or None."""
    given = os.environ.get(ENV, "").strip()
    if given in ("off", "fake"):
        return None if given == "off" else "fake"
    if given:
        places = [Path(given)]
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
    """e5 through onnxruntime on the CPU: mean pooling over the attention mask, unit length."""

    def __init__(self, folder: Path, threads: int = 2):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.id, self.dim, self.floor, self.spread = MODEL_ID, DIM, FLOOR, SPREAD
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(MAX_TOKENS)
        self.tokenizer.no_padding()
        self.pad = self.tokenizer.token_to_id("<pad>")
        self.pad = 1 if self.pad is None else self.pad
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, threads)
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        options.enable_cpu_mem_arena = False  # memory goes back after each run instead of staying at the peak
        options.enable_mem_pattern = False
        self.session = ort.InferenceSession(str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"])
        self.inputs = {item.name for item in self.session.get_inputs()}

    def tokens(self, texts: list[str], kind: str) -> list[list[int]]:
        return [encoding.ids for encoding in self.tokenizer.encode_batch(_prefixed(texts, kind))]

    def embed(self, texts: list[str], kind: str = "passage"):
        import numpy as np

        ids = self.tokens(texts, kind)
        out = np.zeros((len(ids), self.dim), dtype=np.float32)
        order = sorted(range(len(ids)), key=lambda i: len(ids[i]))
        at = 0
        while at < len(order):  # runs of similar length, at most TOKENS_PER_RUN padded tokens each
            longest, end = len(ids[order[at]]), at
            while end < len(order) and max(longest, len(ids[order[end]])) * (end - at + 1) <= TOKENS_PER_RUN:
                longest = max(longest, len(ids[order[end]]))
                end += 1
            end = max(end, at + 1)
            rows = [ids[i] for i in order[at:end]]
            width = max(len(row) for row in rows)
            batch = np.full((len(rows), width), self.pad, dtype=np.int64)
            mask = np.zeros((len(rows), width), dtype=np.int64)
            for n, row in enumerate(rows):
                batch[n, :len(row)], mask[n, :len(row)] = row, 1
            feed = {"input_ids": batch, "attention_mask": mask}
            if "token_type_ids" in self.inputs:
                feed["token_type_ids"] = np.zeros_like(batch)
            hidden = self.session.run(None, feed)[0]
            pooled = (hidden * mask[..., None]).sum(1) / np.maximum(mask.sum(1, keepdims=True), 1)
            out[order[at:end]] = pooled
            at = end
        return _unit(out)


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


def load_embedder(threads: int = 2):
    """A new embedder of the available model. Raises EmbedError."""
    found = model_dir()
    if found is None:
        raise EmbedError("의미 검색 모델이 없습니다.")
    if found == "fake":
        return FakeEmbedder()
    try:
        return OnnxEmbedder(found, threads)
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
            con.execute("CREATE TABLE IF NOT EXISTS meta (model VARCHAR, dim INTEGER)")
            held = con.execute("SELECT model, dim FROM meta").fetchall()
            tables = {row[0] for row in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
            if held != [(model_id, dim)] or "vectors" not in tables:
                if not create:
                    con.close()
                    return None
                con.execute("DROP TABLE IF EXISTS vectors")
                con.execute("DELETE FROM meta")
                con.execute("INSERT INTO meta VALUES (?, ?)", [model_id, dim])
                con.execute(f"CREATE TABLE vectors (hash VARCHAR, vec FLOAT[{int(dim)}])")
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

def similar(project, question: str, only: list[str] | None = None, limit: int = CANDIDATES) -> list[dict]:
    """The chunks closest in meaning to `question`, best first: [{"source", "path", "start_line",
    "content", "score"}]. [] when the setting is off, there is no model or no vectors yet, or anything
    fails: search then goes on by words alone. `only` limits it to those sources."""
    if (only is not None and not only) or not question.strip() or not project.warehouse.is_file():
        return []
    try:
        if not enabled() or (key := model_key()) is None:
            return []
        path = cache_path(project, key[0])
        if not path.is_file():
            return []
        asked = question_vector(question[:2000])
        if asked is None:
            return []
        wanted, embedder = [float(x) for x in asked[0]], asked[1]
        within = f"WHERE k.source IN ({', '.join(map(_lit, only))})" if only else ""
        with _lock(path):
            con = open_cache(path, embedder.id, embedder.dim, create=False)
            if con is None:
                return []
            try:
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
    except (Busy, duckdb.Error, EmbedError, OSError, ValueError):
        return []
    best = rows[0][4] if rows else 0
    return [{"source": s, "path": p, "start_line": line, "content": text, "score": round(float(score), 4)}
            for s, p, line, text, score in rows if score >= best - embedder.spread]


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

    def __init__(self, model_id: str, dim: int):
        import numpy  # noqa: F401  (fail here, not in the child, when it is missing)

        options = osdep.background_options()
        self.dim = dim
        self.proc = subprocess.Popen([*osdep.self_command(), "embed-worker"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env={**osdep.child_env(), "PYTHONIOENCODING": "utf-8"}, **options)
        hello = self._read()
        if hello.get("id") != model_id or hello.get("dim") != dim:
            self.close()
            raise EmbedError(hello.get("error") or "의미 검색 작업을 시작하지 못했습니다.")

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
        data = np.frombuffer(base64.b64decode(reply.get("v", "")), dtype="<f4")
        if data.size != len(texts) * self.dim:
            raise EmbedError("의미 검색 작업의 답이 깨졌습니다.")
        return data.reshape(len(texts), self.dim)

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

    def __init__(self, model_id: str, dim: int):
        self.model_id, self.dim = model_id, dim
        self.lock = threading.Lock()
        self.worker: Worker | None = None
        self.timer: threading.Timer | None = None

    def embed(self, texts: list[str], kind: str = "passage"):
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
            try:
                if self.worker is None or self.worker.proc.poll() is not None:
                    self.worker = Worker(self.model_id, self.dim)
                return self.worker.embed(texts, kind)
            except EmbedError:
                self._close()
                raise
            finally:
                self.timer = threading.Timer(IDLE_SECONDS, self.close)
                self.timer.daemon = True
                self.timer.start()

    def _close(self) -> None:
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


def service() -> Service:
    key = model_key()
    if key is None:
        raise EmbedError("의미 검색 모델이 없습니다.")
    with _service_lock:
        if key not in _service:
            _service[key] = Service(*key)
        return _service[key]


@atexit.register
def close_service() -> None:
    with _service_lock:
        found = list(_service.values())
    for item in found:
        item.close()


class Shared:
    """What a job embeds with by default: the shared process."""

    def __init__(self):
        self.dim = service().dim

    def embed(self, texts: list[str]):
        return service().embed(texts, "passage")

    def close(self) -> None:
        pass


def worker_threads() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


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

    try:
        embedder = load_embedder(worker_threads())
    except EmbedError as exc:
        say({"error": str(exc)})
        return 1
    say({"id": embedder.id, "dim": embedder.dim})
    for line in sys.stdin.buffer:
        try:
            asked = json.loads(line)
            kind = "query" if asked.get("kind") == "query" else "passage"
            vectors = embedder.embed([str(t) for t in asked["texts"]], kind)
            say({"v": base64.b64encode(vectors.astype("<f4").tobytes()).decode("ascii")})
        except Exception as exc:  # one bad batch is reported; the job decides
            say({"error": f"{type(exc).__name__}: {exc}"[:300]})
    return 0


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


class Job:
    """Embedding the chunks of one project that have no vector yet."""

    def __init__(self, project, model_id: str, dim: int, make_worker=None):
        self.project, self.model_id, self.dim = project, model_id, dim
        self.path = cache_path(project, model_id)
        self.make_worker = make_worker or Shared
        self.cancel = threading.Event()
        self.state, self.done, self.total, self.error = "idle", 0, 0, None
        self.finished_for: tuple = ()
        self.thread: threading.Thread | None = None
        self.worker = None

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self) -> None:
        self.cancel.clear()
        self.state, self.error = "running", None
        self.thread = threading.Thread(target=self.run, name="askdb-vectors", daemon=True)
        self.thread.start()

    def stop(self, wait: float = 10) -> None:
        self.cancel.set()
        worker = self.worker
        if worker is not None:
            worker.close()  # a worker of its own ends now; the shared one finishes its batch (about a second)
        if self.thread is not None:
            self.thread.join(wait)

    def _plan(self) -> list[str]:
        with _lock(self.path):
            con = open_cache(self.path, self.model_id, self.dim, create=True)
            if con is None:
                raise EmbedError("벡터 파일을 만들지 못했습니다.")
            try:
                with _attached(con, self.project.warehouse):
                    keys = _keys(con)
                    self.total = con.execute(f"SELECT count(DISTINCT hash) FROM {keys}").fetchone()[0]
                    pending = [row[0] for row in con.execute(
                        f"SELECT hash FROM (SELECT hash, min(chunk_id) AS first FROM {keys} GROUP BY hash) "
                        "WHERE hash NOT IN (SELECT hash FROM main.vectors) ORDER BY first").fetchall()]
            finally:
                con.close()
        self.done = self.total - len(pending)
        return pending

    def _texts(self, hashes: list[str]) -> dict[str, str]:
        with _lock(self.path):
            con = open_cache(self.path, self.model_id, self.dim, create=True)
            try:
                with _attached(con, self.project.warehouse):
                    return dict(con.execute(
                        f"SELECT k.hash, any_value(substr(c.content, 1, {MAX_CHARS})) FROM {_keys(con)} k "
                        "JOIN wh.docs.chunks c USING (chunk_id) WHERE k.hash IN (SELECT unnest(?::VARCHAR[])) "
                        "GROUP BY k.hash", [hashes]).fetchall())
            finally:
                con.close()

    def _store(self, rows: list[tuple[str, list[float]]]) -> None:
        with _lock(self.path):
            con = open_cache(self.path, self.model_id, self.dim, create=True)
            try:
                con.execute("BEGIN")
                con.execute("DELETE FROM vectors WHERE hash IN (SELECT unnest(?::VARCHAR[]))", [[h for h, _ in rows]])
                con.executemany(f"INSERT INTO vectors VALUES (?, ?::FLOAT[{self.dim}])", rows)
                con.execute("COMMIT")
            finally:
                con.close()

    def _prune(self) -> None:
        """Vectors no chunk has any more (files changed or removed)."""
        with _lock(self.path):
            con = open_cache(self.path, self.model_id, self.dim, create=True)
            try:
                with _attached(con, self.project.warehouse):
                    con.execute(f"DELETE FROM main.vectors WHERE hash NOT IN (SELECT hash FROM {_keys(con)})")
                con.execute("CHECKPOINT")
            finally:
                con.close()

    def run(self) -> None:
        warehouse = self.project.warehouse
        stamp = _stamp(warehouse)
        try:
            import numpy as np

            pending = self._plan() if stamp else []
            while pending and not self.cancel.is_set():
                batch, pending = pending[:BATCH], pending[BATCH:]
                texts = self._texts(batch)
                batch = [h for h in batch if h in texts]
                if batch:
                    if self.worker is None:
                        self.worker = self.make_worker()
                        if self.cancel.is_set():
                            break
                    vectors = self.worker.embed([texts[h] for h in batch])
                    rows = [(h, [float(x) for x in vector]) for h, vector in zip(batch, vectors)
                            if np.all(np.isfinite(vector))]
                    if rows:
                        self._store(rows)
                    self.done += len(batch)
                if _stamp(warehouse) != stamp:  # a sync replaced the warehouse: what is missing now
                    stamp = _stamp(warehouse)
                    pending = self._plan() if stamp else []
            if self.cancel.is_set():
                self.state = "stopped"
            else:
                if stamp:
                    self._prune()
                self.state, self.finished_for = "done", stamp
        except Exception as exc:
            if self.cancel.is_set():
                self.state = "stopped"
            else:
                self.state, self.finished_for = "failed", stamp  # not tried again on its own until a sync
                self.error = str(exc)[:300] if isinstance(exc, EmbedError) else f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            worker, self.worker = self.worker, None
            if worker is not None:
                worker.close()


_jobs: dict[str, Job] = {}
_jobs_lock = threading.Lock()
_held: set[str] = set()  # projects whose job the person stopped: not started again on its own


def _job(project, key) -> Job:
    name = str(project.root)
    job = _jobs.get(name)
    if job is None or job.model_id != key[0]:
        job = _jobs[name] = Job(project, *key)
    job.project = project
    return job


def start(project, auto: bool = True, make_worker=None) -> bool:
    """Start the job of `project` unless it runs, is not needed, or (`auto`) the person stopped it.
    Never blocks on the model."""
    key = model_key()
    if key is None or not project.warehouse.is_file() or not enabled():
        return False
    with _jobs_lock:
        name = str(project.root)
        if auto and name in _held:
            return False
        _held.discard(name)
        job = _job(project, key)
        if make_worker is not None:
            job.make_worker = make_worker
        if job.running() or (auto and job.state in ("done", "failed") and job.finished_for == _stamp(project.warehouse)):
            return False
        job.start()
        return True


def stop(project, hold: bool = True) -> None:
    """Stop the job of `project`; `hold`: it stays stopped until started by hand or a sync ends."""
    name = str(project.root)
    with _jobs_lock:
        job = _jobs.get(name)
        if hold:
            _held.add(name)
    if job is not None and job.running():
        job.stop()


def synced(project) -> None:
    """A sync ended: the person's stop no longer holds, and what is new is embedded."""
    with _jobs_lock:
        _held.discard(str(project.root))
    start(project)


def stop_all(wait: bool = True) -> None:
    """Every job ends (shutdown, a move of the data folder); they start again on their own later."""
    with _jobs_lock:
        jobs = list(_jobs.values())
    for job in jobs:
        job.cancel.set()
    for job in jobs:
        if job.running():
            job.stop(wait=5 if wait else 0)
    if wait:
        close_service()


def rebuild(project, make_worker=None) -> bool:
    """다시 만들기: the vector file of this model is thrown away and made again."""
    key = model_key()
    if key is None:
        return False
    stop(project, hold=False)
    path = cache_path(project, key[0])
    with _lock(path):
        _discard(path)
    with _jobs_lock:
        job = _jobs.get(str(project.root))
        if job is not None:
            job.state, job.done, job.total, job.finished_for = "idle", 0, 0, ()
    return start(project, auto=False, make_worker=make_worker)


def _counts(project, key) -> tuple[int, int] | None:
    """(chunks with a vector, chunks) from the files; None when they cannot be read now."""
    path = cache_path(project, key[0])
    try:
        with _lock(path):
            con = open_cache(path, key[0], key[1], create=False)
            if con is None:
                return None
            try:
                with _attached(con, project.warehouse):
                    keys = _keys(con)
                    total = con.execute(f"SELECT count(DISTINCT hash) FROM {keys}").fetchone()[0]
                    done = con.execute(f"SELECT count(DISTINCT k.hash) FROM {keys} k "
                                       "WHERE k.hash IN (SELECT hash FROM main.vectors)").fetchone()[0]
            finally:
                con.close()
    except (Busy, duckdb.Error, OSError):
        return None
    return done, total


def status(project) -> dict:
    """What 설정 › 검색 shows."""
    key = model_key()
    on = enabled()
    out = {"model": {"name": LABEL, "licence": LICENCE, "present": key is not None},
           "enabled": on, "state": "missing" if key is None else "off" if not on else "idle",
           "done": 0, "total": 0, "bytes": 0, "error": None}
    if key is None:
        return out
    path = cache_path(project, key[0])
    with contextlib.suppress(OSError):
        out["bytes"] = sum(p.stat().st_size for p in (path, path.with_name(path.name + ".wal")) if p.exists())
    with _jobs_lock:
        job = _jobs.get(str(project.root))
        held = str(project.root) in _held
    if job is not None and job.model_id == key[0] and (job.running() or job.state in ("stopped", "failed")):
        out.update(state="running" if job.running() else job.state, done=job.done, total=job.total, error=job.error)
    elif project.warehouse.is_file():
        counts = _counts(project, key)
        if counts is not None:
            out["done"], out["total"] = counts
            if counts[1] and counts[0] >= counts[1]:
                out["state"] = "done" if on else "off"
        if held and out["state"] == "idle":
            out["state"] = "stopped"
    if not on:
        out["state"] = "off"
    out["words"] = STATE_WORDS[out["state"]]
    return out


def tick(projects) -> None:
    """The scheduler's pass: a job for each project whose warehouse changed since its last run."""
    for project in projects:
        with contextlib.suppress(Exception):
            start(project)


def wait_idle(project, seconds: float = 30) -> None:
    """For tests: until the job of `project` has ended."""
    job = _jobs.get(str(project.root))
    end = time.monotonic() + seconds
    while job is not None and job.running() and time.monotonic() < end:
        time.sleep(0.02)
