"""What a comparison calculated is kept by content: hits, misses, bounds, isolation."""
import json
import time

import pytest

from askdb import diffcache, diffs, sources
from askdb.config import Project
from test_diffs import commit, logged, repository  # noqa: F401


@pytest.fixture(autouse=True)
def fresh():
    diffcache.STORE.clear()
    yield
    diffcache.STORE.clear()


def project(tmp_path, name="p"):
    p = Project(tmp_path / name)
    p.init()
    return p


def two_commits(tmp_path, files=30):
    root = tmp_path / "repo"
    first = repository(root, {f"f{i}.py": f"x = {i}\n" * 5 for i in range(files)})
    second = commit(root, {f"f{i}.py": f"x = {i}\ny = {i}\n" * 5 for i in range(files)})
    return root, first, second


def test_second_ask_does_not_run_git_again(tmp_path, logged):
    root, a, b = two_commits(tmp_path, 3)
    p = project(tmp_path)
    one = diffs.compare_git(root, {}, a, b, "f1.py", 3, None, p)
    ran = len(logged)
    two = diffs.compare_git(root, {}, a, b, "f1.py", 3, None, p)
    other = diffs.compare_git(root, {}, a, b, "f2.py", 3, None, p)
    assert one == two and one["patch"]["text"] and other["patch"]["path"] == "f2.py"
    patches = [c for c in logged[ran:] if c[0] == "diff" and "--unified" in " ".join(c)]
    assert len(patches) == 1  # only f2.py; f1.py came from the store, and the listing too
    assert not any("--numstat" in c for c in logged[ran:])


def test_context_and_commits_are_part_of_the_key(tmp_path, logged):
    root, a, b = two_commits(tmp_path, 2)
    p = project(tmp_path)
    three = diffs.compare_git(root, {}, a, b, "f0.py", 3, None, p)["patch"]["text"]
    every = diffs.compare_git(root, {}, a, b, "f0.py", "all", None, p)["patch"]["text"]
    later = commit(root, {"f0.py": "z\n"})
    changed = diffs.compare_git(root, {}, a, later, "f0.py", 3, None, p)["patch"]["text"]
    assert len({three != changed, every != changed}) == 1 and changed != three


def test_hidden_files_are_never_served_from_the_store(tmp_path):
    root, a, b = two_commits(tmp_path, 1)
    p = project(tmp_path)
    diffs.compare_git(root, {}, a, b, "f0.py", 3, None, p)
    with pytest.raises(diffs.DiffError) as caught:
        diffs.compare_git(root, {"exclude": ["f0.py"]}, a, b, "f0.py", 3, None, p)
    assert caught.value.status == 403


def test_texts_are_kept_by_their_hash(tmp_path):
    p = project(tmp_path)
    one = diffs.unified("a\nb\n", "a\nc\n", "x", "y", 3, p)
    assert diffcache.STORE.hits == 0
    assert diffs.unified("a\nb\n", "a\nc\n", "x", "y", 3, p) == one and diffcache.STORE.hits == 1
    changed = diffs.unified("a\nb\n", "a\nd\n", "x", "y", 3, p)
    assert changed != one and "+d" in changed["text"]


def test_another_project_never_gets_it(tmp_path):
    one, two = project(tmp_path, "one"), project(tmp_path, "two")
    diffs.unified("a\n", "b\n", "x", "y", 3, one)
    assert diffcache.STORE.get(two, diffcache.key_of(two.root, "text", diffcache.text_hash("a\n"),
                                                     diffcache.text_hash("b\n"), "x", "y", 3)) is None
    before = diffcache.STORE.hits
    diffs.unified("a\n", "b\n", "x", "y", 3, two)
    assert diffcache.STORE.hits == before
    assert len(list((two.repos / "_diffcache").glob("*.json"))) == 1  # its own, apart from the first
    assert diffcache.key_of(one.root, "k") != diffcache.key_of(two.root, "k")


def test_memory_and_disk_are_bounded(tmp_path):
    p = project(tmp_path)
    store = diffcache.Store(entries=5, size=10_000, files=8, disk=100_000)
    for i in range(30):
        store.put(p, diffcache.key_of(p.root, i), {"text": "x" * 100, "i": i})
        time.sleep(0.002)
    assert len(store.memory) <= 5 and store.used <= 10_000
    assert len(list((p.repos / "_diffcache").glob("*.json"))) <= 8
    assert store.get(p, diffcache.key_of(p.root, 29))["i"] == 29  # the newest survives
    assert store.get(p, diffcache.key_of(p.root, 0)) is None  # the oldest was dropped from disk too
    store.put(p, "huge", {"text": "x" * (diffcache.MAX_ONE + 1)})
    assert store.get(p, "huge") is None


def test_disk_survives_a_restart_and_is_redacted_text_only(tmp_path):
    p = project(tmp_path)
    one = diffs.unified('password = "hunter22"\n', "b\n", "x", "y", 3, p)
    diffcache.STORE.clear()  # memory gone, disk stays
    again = diffs.unified('password = "hunter22"\n', "b\n", "x", "y", 3, p)
    assert one == again
    for file in (p.repos / "_diffcache").glob("*.json"):
        assert "hunter22" not in file.read_text(encoding="utf-8")
        json.loads(file.read_text(encoding="utf-8"))


def test_fifty_files_are_faster_the_second_time(tmp_path, capsys):
    root, a, b = two_commits(tmp_path, 50)
    p = project(tmp_path)
    t = time.perf_counter()
    for i in range(50):
        diffs.compare_git(root, {}, a, b, f"f{i}.py", 3)  # as before: nothing kept
    plain = time.perf_counter() - t
    t = time.perf_counter()
    for i in range(50):
        diffs.compare_git(root, {}, a, b, f"f{i}.py", 3, None, p)
    first = time.perf_counter() - t
    t = time.perf_counter()
    for i in range(50):
        diffs.compare_git(root, {}, a, b, f"f{i}.py", 3, None, p)
    again = time.perf_counter() - t
    with capsys.disabled():
        print(f"\n50 files: before {plain:.2f}s, first with store {first:.2f}s, again {again:.3f}s")
    assert again < plain


def test_a_change_of_the_redaction_rules_asks_for_new_keys(tmp_path, monkeypatch):
    from askdb import ingest
    before = diffcache.key_of(tmp_path, "a", "b")
    assert diffcache.key_of(tmp_path, "a", "b") == before
    monkeypatch.setattr(ingest, "SECRET_PATTERNS", [*ingest.SECRET_PATTERNS, (r"xyz\d+", "[REDACTED]")])
    assert diffcache.key_of(tmp_path, "a", "b") != before
