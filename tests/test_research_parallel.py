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


@pytest.mark.parametrize("old", [3, 8])
def test_unchosen_defaults_migrate_without_overriding_an_agent_preference(old):
    assert research.concurrency() == research.settings_view()["max_concurrency"] == 16
    path = research.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"concurrency": old, "max_calls": 150}), encoding="utf-8")
    assert research.concurrency() == 16
    research.save_settings({"used": True})
    assert not research.load_settings()["concurrency_set"]
    subwork.save_settings({"workers": 2})
    assert research.concurrency() == 2


@pytest.mark.parametrize("value", range(1, 17))
def test_deliberate_research_setting_overrides_agent_and_survives_saving(value):
    subwork.save_settings({"workers": 2})
    research.save_settings({"concurrency": value})
    research.save_settings({"max_calls": 100})
    assert research.concurrency() == research.settings_view()["concurrency"] == value


@pytest.mark.parametrize("value", range(17, 21))
def test_cap_legacy_settings_and_inherited_workers_but_reject_new_out_of_range_values(value):
    agent = subwork.settings_path()
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text(json.dumps({"workers": value}), encoding="utf-8")
    assert research.concurrency() == 16
    subwork.save_settings({"workers": 2})
    research.settings_path().write_text(json.dumps({"concurrency": value, "concurrency_set": True}), encoding="utf-8")
    assert research.load_settings()["concurrency"] == research.concurrency() == 16
    with pytest.raises(ValueError):
        research.save_settings({"concurrency": value})


@pytest.mark.parametrize("wanted,depth", [(8, "normal"), (16, "normal"), (16, "deep")])
def test_as_many_in_flight_as_set(project, wanted, depth):
    if wanted != 16:
        research.save_settings({"concurrency": wanted})
    store = new(project, depth=depth, max_rounds=0)
    fake = Checking(plan=[f"병렬 질문 {i}" for i in range(24)], delay=0.15)
    engine = research.Engine(project, store.id, models=fake, live_names=[])
    state = asyncio.run(engine.run())
    assert state["status"] == "done", state
    assert fake.peak == wanted and state["estimate"]["workers"] == wanted
    assert fake.subs == (16 if depth == "normal" else 24)


def test_old_run_is_bounded_by_the_research_ceiling_and_global_limit(project, monkeypatch):
    store = new(project, concurrency=20, depth="deep", max_rounds=0)
    fake = Checking(plan=[f"질문 번호 {i}" for i in range(24)], delay=0.05)
    engine = research.Engine(project, store.id, models=fake, live_names=[])
    assert engine.wanted() == engine.limit() == 16
    monkeypatch.setattr(research, "global_limit", lambda: 5)
    state = asyncio.run(engine.run())
    assert state["status"] == "done" and state["concurrency"] == 16
    assert fake.peak == state["estimate"]["workers"] == 5


def test_short_plans_do_not_gain_extra_work(project):
    store = new(project, max_rounds=0)
    fake = Fake(plan=[f"질문 번호 {i}" for i in range(4)])
    state = asyncio.run(research.Engine(project, store.id, models=fake, live_names=[]).run())
    assert state["status"] == "done" and fake.subs == 4 and state["estimate"]["workers"] == 4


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
