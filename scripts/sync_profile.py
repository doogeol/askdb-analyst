"""Measure a local AskDB sync end to end, offline, using an isolated temporary project.

    python scripts/sync_profile.py --runs 3 [--checkout /path/to/another/askdb]

This exercises the real EML reader process, not Outlook COM or PST. Each run uses 508 saved
messages, 500 documents and a separate 1,000-file upload bundle. Setup and verification are outside the measured sync intervals.
"""
import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    options = parser.parse_args()
    if options.runs < 1:
        parser.error("--runs must be positive")
    checkout = options.checkout.resolve()
    if not (checkout / "askdb/model.py").is_file():
        parser.error("--checkout must contain askdb/model.py")
    sys.path.insert(0, str(checkout))
    os.environ["PYTHONPATH"] = os.pathsep.join([str(checkout), *filter(None, [os.getenv("PYTHONPATH")])])
    with tempfile.TemporaryDirectory(prefix="askdb-sync-bench-") as scratch:
        root = Path(scratch)
        os.environ.update(ASKDB_CONFIG_DIR=str(root / "config"), ASKDB_DATA_DIR=str(root / "data"))
        from askdb import __version__, reuse

        letters = root / "letters"
        letters.mkdir()
        for i in range(508):
            (letters / f"{i:04d}.eml").write_bytes((
                "From: Sender <sender@example.org>\r\nTo: Team <team@example.org>\r\n"
                f"Subject: Minute {i:04d}\r\nDate: Thu, 01 Jan 2026 12:34:56 +0900\r\n"
                f"Content-Type: text/plain; charset=utf-8\r\n\r\n회의록 {i:04d} 비용 정산에 관한 질의\r\n"
            ).encode())
        for run in range(options.runs):
            folder = root / f"files{run}"
            folder.mkdir()
            for i in range(500):
                (folder / f"{i:04d}.md").write_text(f"물품 {i:04d} 담당자와 거래 내역", encoding="utf-8")
        # Keep the production guard for files written on coarse filesystems.
        time.sleep(reuse.RACY_NS / 1e9 + 0.15)
        records = [measure(root, letters, root / f"files{i}", i) for i in range(options.runs)]
    targets = {"initial": 8000, "unchanged": 1000, "selected": 2000, "uploads": 400}
    medians = {stage: statistics.median(r[stage]["ms"] for r in records) for stage in targets}
    print(json.dumps({"version": __version__, "samples": records, "median_ms": medians,
                      "targets_ms": targets, "within_targets": {k: medians[k] <= t for k, t in targets.items()}},
                     ensure_ascii=False, indent=2))


def measure(root, letters, folder, run):
    from askdb import model, sources
    from askdb.config import Project
    from askdb.db import run_query

    project = Project(root / f"project{run}")
    project.init()
    sources.add(project, str(letters), name="letters")
    sources.add(project, str(folder), name="files")

    def query(sql):
        return run_query(project.warehouse, sql)["rows"]

    def sync(**kwargs):
        start = time.perf_counter()
        stats = model.sync(project, pull=False, progress=lambda event: None, **kwargs)
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        documents = dict(query("SELECT source, count(*) FROM docs.files GROUP BY source"))
        messages = query("SELECT count(*), count(DISTINCT subject) FROM model.letters__mails")[0]
        if messages != [508, 508] or documents != {"letters": 508, "files": 500}:
            raise RuntimeError(f"Incorrect warehouse counts: {messages}, {documents}")
        if stats["problems"] or stats["reading"]["unreadable"]:
            raise RuntimeError("Unexpected failed input")
        return {"ms": elapsed, "mail_rows": messages[0], "documents": documents["files"],
                "parsed": stats["reading"]["read"], "unchanged": stats["reading"]["unchanged"]}

    initial = sync()
    unchanged = sync()
    if unchanged["parsed"] or unchanged["unchanged"] != 1008:
        raise RuntimeError("Unchanged inputs were reopened")
    (folder / "0000.md").write_text("최신 변경 내용", encoding="utf-8")
    letters.rename(root / "disconnected")  # an unselected, temporarily offline source
    try:
        selected = sync(only=["files"])
        if selected["parsed"] != 1 or query(
            "SELECT content FROM docs.chunks WHERE source='files' AND path='0000.md'"
        ) != [["최신 변경 내용"]]:
            raise RuntimeError("Selected change was missed or unchanged files were parsed")
        (folder / "0000.md").unlink()
        (folder / "added.md").write_text("추가 문서", encoding="utf-8")
        replacement = sync(only=["files"])
        if query("SELECT path FROM docs.files WHERE source='files' AND path IN ('0000.md','added.md')") != [["added.md"]]:
            raise RuntimeError("Deleted or added file not reflected")
    finally:
        (root / "disconnected").rename(letters)
    return {"initial": initial, "unchanged": unchanged, "selected": selected, "replacement": replacement,
            "uploads": measure_uploads(root / f"uploads{run}")}


def measure_uploads(path):
    from askdb import model, sources, uploads
    from askdb.config import Project
    from askdb.db import run_query

    project = Project(path)
    project.init()
    bundle = sources.add(project, "", "incoming", kind="files", exclude=["skip*.md"])
    directory = uploads.bundle_dir(project, bundle)
    for i in range(1000):
        (directory / f"{'skip' if i % 2 else 'take'}{i:04d}.md").write_text("정산 내역", encoding="utf-8")
    start = time.perf_counter()
    stats = model.sync(project, pull=False, progress=lambda event: None)
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    counts = run_query(project.warehouse, "SELECT (SELECT count(*) FROM agents.uploads), "
                       "(SELECT count(*) FROM agents.skipped WHERE reason='excluded'), "
                       "(SELECT count(*) FROM docs.files)")["rows"][0]
    if counts != [1000, 500, 500] or stats["problems"]:
        raise RuntimeError(f"Unexpected upload counts: {counts}")
    return {"ms": elapsed, "listed": counts[0], "excluded": counts[1], "documents": counts[2]}


if __name__ == "__main__":
    main()
