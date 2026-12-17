"""Shared by the tests of the scheduled jobs: a small synced project, a fake model and an engine."""
import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from askdb import backends, runq, sched, sched_model, sched_run, sched_when, web, wiki, wiki_fs
from test_wiki import make_project

DOCS = {"glossary.md": "# 용어\n순매출: 총매출에서 환불을 뺀 값이다.\n",
        "guide.md": "# 안내\n환불 요청은 7일 안에 처리한다.\n"}
CHOICE = backends.Choice("opencode", None, "saved")
FOLDER = "백과/제품"


class Fake:
    """`sched_model.run_model`: `ops` answers a plan, `body` a page."""

    def __init__(self):
        self.calls, self.ops, self.body, self.fail = [], None, "환불을 뺀 값이다 [1].", None

    async def __call__(self, ctx, job, purpose, prompt, *, project, choice):
        self.calls.append((purpose, prompt))
        if self.fail is not None:
            raise self.fail
        if purpose == "plan":
            ops = self.ops if self.ops is not None else [
                {"op": "create", "page": "순매출", "title": "순매출", "from": ["d1"], "why": "용어"}]
            return ops if isinstance(ops, str) else json.dumps(ops, ensure_ascii=False)
        return self.body(prompt) if callable(self.body) else self.body


def definition(**more):
    return {"name": "제품", "kind": "encyclopedia", "instruction": "용어를 정리하세요.",
            "inputs": {"sources": ["shop"]}, "target": {"wiki_folder": FOLDER}, "mode": "auto", **more}


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path, documents=dict(DOCS), shop=False)


@pytest.fixture
def fake(monkeypatch):
    model = Fake()
    monkeypatch.setattr(sched_model, "run_model", model)
    monkeypatch.setattr(sched_model, "resolve", lambda project, job: CHOICE)
    monkeypatch.setattr(sched_run, "WAIT_POLL", 0.01)
    monkeypatch.setattr(sched_run, "MIN_FREE", 0)
    return model


class Ctx:
    def __init__(self, project):
        self.project, self.hub = project, web.Hub()
        self.workspace = project.root.parent
        self.slots, self.maintenance, self.app_state = runq.RunQueue(lambda: 20), {}, {}

    def project_names(self):
        return ["shop"]

    def open_named(self, name):
        return name, self.project, self.hub


@pytest.fixture
def engine(project):
    return sched_run.Engine(Ctx(project))


def run(engine, job, trigger="manual"):
    async def go():
        rid = engine.start("shop", job["id"], trigger)
        await engine.entries["shop", job["id"]].task
        return rid

    rid = asyncio.run(go())
    return sched.run_of(engine.ctx.project, job["id"], rid)


def change_doc(project, name, text):
    from askdb.model import sync

    (project.root.parent.parent / "data" / name).write_text(text, encoding="utf-8")
    sync(project)


def page(project, name="순매출"):
    return wiki.whole(wiki.find(project, f"{FOLDER}/{name}"))


def edit(project, rel, old, new):
    found = wiki.find(project, rel)
    wiki.write_file(found.path, found.raw.decode("utf-8").replace(old, new))
