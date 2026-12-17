"""With '대화 세션 유지' off, what askdb hands to the CLIs equals 0.8.9 (docs/design-keep-session.md §10 test 1).

The goldens in `golden_keepsession/` were recorded from a7c4454. `ASKDB_GOLDEN_UPDATE=1` rewrites them.
Recorded per process askdb starts in a run folder: argv, stdin, the names of the environment variables
it adds or changes, and the files of the run folder. No real CLI is run."""
import asyncio
import contextlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from askdb import apps, backends, research, sources, wiki_build
from askdb.config import Project
from askdb.model import sync
from test_apps import claude, codex  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the goldens are of the POSIX command lines")

GOLDEN = Path(__file__).parent / "golden_keepsession"
SHOP = Path(__file__).parent.parent / "examples" / "shop"
REPO = Path(__file__).parent.parent
OFF_SETTINGS = {"keep_session": {"on": False}}  # applied once the setting exists
HISTORY = [{"role": "user", "content": "지난달 주문 수는?"}, {"role": "assistant", "content": "지난달 주문은 3건입니다."},
           {"role": "user", "content": "그중 환불은?"}, {"role": "assistant", "content": "환불은 1건입니다."}]
ONE_SHOT_PROMPT = ("askdb 위키 작업(쓰기)\n아래 자료로 '매출' 문서를 쓰세요. SELECT '0a1b2c' AS nonce\n\n"
                   "[자료]\n매출은 결제 완료(status = paid) 주문 금액의 합이다.\n\n"
                   "report 도구의 answer 에 문서 글만 넣으세요.")
RESEARCH_PROMPT = ("askdb 깊이 조사(계획)\n질문: 매출이 왜 줄었나? SELECT '0a1b2c' AS nonce\n\n"
                   "report 도구의 answer 에 계획만 넣으세요.")


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    base = tmp_path_factory.mktemp("keepoff")
    shutil.copytree(SHOP / "data", base / "data")
    p = Project(base / "shop")
    p.init()
    sources.add(p, str(base / "data"), "shop")
    sync(p)
    return p


@pytest.fixture(autouse=True)
def bare_environment(monkeypatch):
    """What askdb "adds" must not depend on what the shell that runs the tests already had."""
    for name in list(os.environ):
        if name.upper().startswith(("CLAUDE", "ANTHROPIC", "CODEX", "OPENAI", "OPENCODE", "DISABLE_", "MCP_")) \
                or name.upper().endswith("_PROXY"):
            monkeypatch.delenv(name)


def apply_off():
    if "keep_session" in backends.defaults():
        backends.update_settings(OFF_SETTINGS)


def unit(kind: str, root: Path):
    """A unit in context, as the web app sets one, so that only the setting keeps the run one-shot."""
    if importlib.util.find_spec("askdb.keepsession") is None:
        return contextlib.nullcontext()
    from askdb import keepsession

    return keepsession.unit(root, kind, f"golden-{kind}")


class Recorder:
    """Wraps `backends.spawn` and `backends.feed`; keeps the processes started in a run folder."""

    def __init__(self, monkeypatch, replace):
        self.calls, self.replace, self.pipes = [], replace, {}
        spawn, feed = backends.spawn, backends.feed

        async def spawned(argv, cwd, env=None, piped_input=False):
            run_dir, entry = Path(cwd).parent, None
            if run_dir.name.startswith("askdb-run-") or "sessions" in run_dir.parts:
                entry = {"argv": [str(a) for a in argv], "cwd": str(cwd),
                         "env_added": None if env is None else sorted(
                             n for n in env if os.environ.get(n) != env[n]),
                         "stdin": None,
                         "files": {p.relative_to(run_dir).as_posix(): p.read_text(encoding="utf-8", errors="replace")
                                   for p in sorted(run_dir.rglob("*")) if p.is_file()}}
                self.calls.append(entry)
            proc = await spawn(argv, cwd, env, piped_input)
            if entry is not None and piped_input:
                self.pipes[proc.stdin] = entry
            return proc

        async def fed(stream, text):
            if stream in self.pipes:
                self.pipes[stream]["stdin"] = text
            await feed(stream, text)

        monkeypatch.setattr(backends, "spawn", spawned)
        monkeypatch.setattr(backends, "feed", fed)

    def take(self) -> list:
        found, self.calls = self.calls, []
        return [self.normalise(entry) for entry in found]

    def normalise(self, value):
        if isinstance(value, dict):
            return {key: self.normalise(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.normalise(item) for item in value]
        if not isinstance(value, str):
            return value
        for old, new in self.replace:
            value = value.replace(old, new)
        value = re.sub(r"askdb-(run|wiki|proof)-[A-Za-z0-9_]+", r"askdb-\1-X", value)
        value = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<UUID>", value)
        value = re.sub(r"(127\.0\.0\.1|localhost):\d{2,}", r"\1:<PORT>", value)
        value = re.sub(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?([+-]\d\d:\d\d|Z)?", "<TIME>", value)
        return value


def replacements(tmp_path: Path, project: Project) -> list:
    pairs = {sys.executable: "<PYTHON>", str(REPO): "<REPO>", str(project.root): "<PROJECT>",
             str(project.root.parent): "<DATA>", str(tmp_path): "<TEST>",
             tempfile.gettempdir(): "<TMP>"}
    for path, name in list(pairs.items()):
        if path != sys.executable:  # resolving it would leave the venv
            pairs[str(Path(path).resolve())] = name
    return sorted(pairs.items(), key=lambda pair: -len(pair[0]))


def record(project: Project, choice, recorder: Recorder) -> dict:
    got = {}
    apply_off()
    with apps.clicked():
        with unit("chat", project.root):
            asyncio.run(backends.ask_cli(project, "금액은?", list(HISTORY), choice))
        got["chat"] = recorder.take()
        with unit("chat", project.root):
            asyncio.run(backends.ask_plain(project, "안녕하세요?", list(HISTORY), choice))
        got["plain"] = recorder.take()
        with unit("wiki", project.root), wiki_build.empty_project() as root:
            asyncio.run(backends.complete(choice, ONE_SHOT_PROMPT, root))
        got["wiki"] = recorder.take()
        with unit("research", project.root):
            asyncio.run(research.Models().run("click", project=project, prompt=RESEARCH_PROMPT))
        got["research"] = recorder.take()
    return got


def compare(name: str, got: dict):
    assert all(got.values()), "nothing was started for: " + ", ".join(k for k, v in got.items() if not v)
    path = GOLDEN / f"{name}.json"
    if os.environ.get("ASKDB_GOLDEN_UPDATE") == "1":
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(json.dumps(got, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    wanted = json.loads(path.read_text(encoding="utf-8"))
    assert got.keys() == wanted.keys()
    for kind in wanted:
        assert got[kind] == wanted[kind], kind


def nothing_kept(tmp_path: Path):
    assert not list(tmp_path.rglob("sessions/*/registry.json"))


def test_claude_code(shop, claude, tmp_path, monkeypatch):
    claude.ready()
    recorder = Recorder(monkeypatch, replacements(tmp_path, shop))
    compare("claude_code", record(shop, claude.choice(), recorder))
    nothing_kept(tmp_path)


def test_codex(shop, codex, tmp_path, monkeypatch):
    codex.ready()
    recorder = Recorder(monkeypatch, replacements(tmp_path, shop))
    compare("codex", record(shop, codex.choice(), recorder))
    nothing_kept(tmp_path)


def test_opencode(shop, fake_cli, tmp_path, monkeypatch):
    backends.update_settings({"backend": "opencode"})
    choice = backends.Choice("opencode", None, "saved")
    result = asyncio.run(backends.prove(choice))
    assert result["ok"], result
    recorder = Recorder(monkeypatch, replacements(tmp_path, shop))
    compare("opencode", record(shop, choice, recorder))
    nothing_kept(tmp_path)
