"""A throw-away askdb server for the note chat browser tests: a project with a wiki of folders and notes, a settings file
that uses the stand-in model of tests/browser/fake_note_claude.py, and (optionally) a conversation seeded with answers."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
NOTE = "노트/설치 안내.md"
BODY = "\n\n".join(f"## 절 {i}\n\n" + "설치 절차 문장입니다. " * 20 for i in range(1, 13))


def make_wiki(project, notes: int = 0) -> None:
    wiki = project.wiki
    for folder in ("노트", "운영/배포"):
        (wiki / folder).mkdir(parents=True, exist_ok=True)
    (wiki / NOTE).write_text(f"# 설치 안내\n\n소개 문단입니다.\n\n{BODY}\n", encoding="utf-8")
    (wiki / "운영" / "점검.md").write_text("# 점검\n\n점검 절차입니다.\n", encoding="utf-8")
    (wiki / "운영" / "배포" / "배포.md").write_text("# 배포\n\n배포 절차입니다.\n", encoding="utf-8")
    for i in range(notes):  # a wiki of three folder levels and many notes (the picker tests)
        folder = wiki / f"분류{i % 4}" / f"하위{i % 3}" / f"세부{i % 2}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"문서 {i:02d}.md").write_text(f"# 문서 {i:02d}\n\n내용 {i}\n", encoding="utf-8")


def seed(project, cid_note: str = NOTE) -> str:
    """A conversation of the note with two answers, the second under another scope. Returns its id."""
    from askdb import chats
    store = chats.ChatStore(project)
    node = store.create("chat", None, "노트: 설치 안내", mode="plain", note={"path": cid_note})
    cid = node["id"]
    refs = [{"k": 1, "path": cid_note, "title": "설치 안내", "heading": "설치 안내", "level": 1, "lines": "1-4", "quote": "소개 문단입니다."},
            {"k": 3, "path": cid_note, "title": "설치 안내", "heading": "절 2", "level": 2, "lines": "9-11", "quote": "설치 절차"},
            {"k": 4, "path": "운영/점검.md", "title": "점검", "heading": "점검", "level": 1, "lines": "1-3", "quote": "점검 절차입니다."}]

    def entry(n, question, text, key, label, sources):
        return {"id": f"e{n}00000000{n}", "question": question, "text": text, "at": "2026-12-17T11:00:00", "mode": "plain",
                "note": {"path": cid_note, "title": "설치 안내", "unsaved": False, "lookup": None, "selection": None, "refs": refs,
                         "scope": {"key": key, "preset": "note", "notes": 1, "folders": 0, "linked": False, "data": False, "label": label},
                         "sources": sources, "notices": []}, "note_cited": [1, 3, 4]}
    note = {"path": cid_note, "title": "설치 안내", "role": "note", "chars": 3000, "sent": 3000, "cut": False, "unsaved": False, "masked": 0}
    found = {"path": "운영/점검.md", "title": "점검", "role": "search", "chars": 900, "sent": 300, "cut": True, "masked": 0}
    store.append(cid, entry(1, "요약해줘", "설치를 다룹니다 [§1]. 절 2에서 설치합니다 [§3]. 점검은 [§4] 입니다.", "aaaa1111", "노트 1", [note]))
    store.append(cid, entry(2, "점검은?", "점검은 운영 폴더에 있습니다 [§4].", "bbbb2222", "노트 1 · 폴더 1", [note, found]))
    return cid


def start(root: Path, config: Path, log: Path, answer: str = "") -> tuple[subprocess.Popen, str]:
    """Settings that use the stand-in model, then the server on a free port. Returns (process, url with its token)."""
    from askdb import apps, backends, cli_claude
    config.mkdir(exist_ok=True)
    claude = config / "claude"
    claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "fake_note_claude.py"}" "$@"\n', encoding="utf-8")
    claude.chmod(0o755)
    (config / "settings.json").write_text(json.dumps({"backend": "claude_code", "claude_code": {"consent": apps.new_consent(cli_claude, "plan")}}), encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("ANTHROPIC_", "CLAUDE_CODE_"))}
    env.update(ASKDB_CONFIG_DIR=str(config), FAKE_LOG=str(log), FAKE_ANSWER=answer)
    env[backends.variable_of(cli_claude)] = str(claude)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "askdb", "web", "--no-open", "--port", str(port), str(root)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", env=env)
    line = ""
    for _ in range(100):
        line = proc.stdout.readline()
        if "token=" in line:
            break
    url = line.split("askdb 웹:")[1].strip()
    for _ in range(50):
        try:
            urllib.request.urlopen(url, timeout=1)
            break
        except OSError:
            time.sleep(0.2)
    return proc, url
