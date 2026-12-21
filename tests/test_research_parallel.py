"""딥리서치: how many sub-questions really run at once, a setting changed mid-run, and the words that say why
fewer run than set. Fake models only."""
from __future__ import annotations

import asyncio
import json

import pytest

from askdb import research, subwork
from test_research import Fake, new
from test_subwork_research import Checking


@pytest.fixture
def project(tmp_path):
    from askdb.config import Project

    project = Project(tmp_path / "ws" / "shop")
    project.init()
    project.warehouse.touch()
    return project


@pytest.fixture(autouse=True)
def limit(monkeypatch):
    monkeypatch.setattr(research, "global_limit", lambda: 20)


def test_default_is_eight_and_the_old_default_migrates(monkeypatch):
    assert research.load_settings()["concurrency"] == 8 and research.wanted_workers(research.load_settings()) == 8
    research.settings_path().parent.mkdir(parents=True, exist_ok=True)
    research.settings_path().write_text(json.dumps({"concurrency": 3, "max_calls": 150}), encoding="utf-8")
    assert research.load_settings()["concurrency"] == 8  # 3 written by an old save, never chosen
    research.settings_path().write_text(json.dumps({"concurrency": 3, "concurrency_set": True}), encoding="utf-8")
    assert research.wanted_workers(research.load_settings()) == 3  # chosen: kept
    research.save_settings({"concurrency": 20})  # up to the app's own most
    assert research.concurrency() == 20
    with pytest.raises(ValueError):
        research.save_settings({"concurrency": 21})


@pytest.mark.parametrize("wanted,depth", [(8, "normal"), (20, "deep")])
def test_as_many_in_flight_as_set(project, wanted, depth):
    research.save_settings({"concurrency": wanted, "max_calls": 500})
    store = new(project, depth=depth, max_rounds=0)
    fake = Checking(plan=[f"병렬 질문 {i}" for i in range(24)], delay=0.15)
    engine = research.Engine(project, store.id, models=fake, live_names=[])
    state = asyncio.run(engine.run())
    assert state["status"] == "done", state
    assert fake.peak == wanted


def test_a_setting_saved_mid_run_applies_from_the_next_start(project, monkeypatch):
    monkeypatch.setattr(subwork._Places, "TICK", 0.05)
    research.save_settings({"concurrency": 2})
    store = new(project, max_rounds=0)
    fake = Fake(plan=[f"질문 {i}" for i in range(12)], delay=0.3)

    async def scenario():
        engine = research.Engine(project, store.id, models=fake, live_names=[])
        task = asyncio.create_task(engine.run())
        for _ in range(200):
            await asyncio.sleep(0.01)
            if fake.running == 2:
                break
        assert fake.peak == 2
        research.save_settings({"concurrency": 6})
        state = await task
        return state

    state = asyncio.run(scenario())
    assert state["status"] == "done" and fake.peak == 6 and state["concurrency"] == 6


def test_the_reason_is_said_in_words():
    said = research.explain(8, 8, 3, 4, total=20, connection=3)
    assert said["line"] == "8개로 설정 · 지금 3개 진행 (연결 한도 3 / 대기열)" and said["link"] == "connection"
    said = research.explain(8, 8, 5, 2, total=5)
    assert said["line"].startswith("8개로 설정 · 지금 5개 진행 (전체 한도 5") and said["link"] == "chat"
    said = research.explain(8, 8, 6, 2, total=20, others=12, free=1)
    assert "마지막 한 자리는 사람 질문용" in said["line"] and "대기열: 다른 실행 12개" in said["line"]
    said = research.explain(8, 3, 3, 0, total=20)
    assert said["line"] == "8개로 설정 · 지금 3개 진행 (남은 일 3개)" and said["link"] is None
    assert research.explain(8, 8, 8, 4, total=20)["line"] == "8개로 설정 · 지금 8개 진행"


def test_the_running_view_says_how_many_and_why(project):
    research.save_settings({"concurrency": 4})
    store = new(project, max_rounds=0)
    lines = []
    fake = Fake(plan=[f"질문 {i}" for i in range(8)], delay=0.05)
    engine = research.Engine(project, store.id, models=fake, live_names=[], gate=asyncio.Semaphore(2),
                             capacity=lambda: {"total": 20, "connection": 2, "others": 0, "free": 18})
    engine.on_change = lambda rid: lines.append((research.view(project, rid, running=True).get("parallel") or {}).get("line"))
    asyncio.run(engine.run())
    assert any(line and line.startswith("4개로 설정 · 지금") and "연결 한도 2" in line for line in lines), lines
