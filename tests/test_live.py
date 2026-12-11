"""Real model, real MCP server. Run with `pytest -m live`; needs API credentials."""
import asyncio
import os
import shutil
from pathlib import Path

import pytest

from askdb import sources
from askdb.agent import analyst
from askdb.config import Project
from askdb.model import sync

SHOP = Path(__file__).parent.parent / "examples" / "shop"

pytestmark = [pytest.mark.live, pytest.mark.skipif(
    not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")),
    reason="Claude API credentials are not set")]


def test_live_question(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    p = Project(tmp_path / "project")
    p.init()
    shutil.copytree(SHOP / "data", tmp_path / "data")
    sources.add(p, str(tmp_path / "data"), "shop")
    shutil.copy(SHOP / "overrides.yml", p.overrides)
    sync(p)

    got = []
    asyncio.run(analyst(p, ["2026년 11월 매출은?"], lambda _, a: got.append(a)))
    answer = got[0]
    assert "실행 오류" not in answer.text, answer.text
    assert answer.sql and answer.result, answer.text
    assert any(155000 in row for row in answer.result["rows"]), answer.result
