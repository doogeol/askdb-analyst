"""The stand-in for Claude Code of tests/fakes/fake_claude.py with one change: a question of 일반 대화 is answered
with FAKE_ANSWER (default: an answer that cites two passages of the note, `[§1]` and `[§3]`). FAKE_DELAY and FAKE_LOG
work as there. Used by the note chat browser tests."""
import os
import sys
from pathlib import Path

FAKE = Path(__file__).resolve().parent.parent / "fakes" / "fake_claude.py"
ANSWER = os.environ.get("FAKE_ANSWER") or "이 노트는 설치를 다룹니다 [§1]. 먼저 내려받고 [§3] 그다음 설치합니다."
source = FAKE.read_text(encoding="utf-8").replace('"일반 답입니다."', "ANSWER_TEXT")
exec(compile("ANSWER_TEXT = " + repr(ANSWER) + "\n" + source, str(FAKE), "exec"), {"__name__": "__main__", "__file__": str(FAKE)})
