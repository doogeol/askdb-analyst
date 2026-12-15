"""The trust screens (design spec-trust §10): the page, the report route, the learner switch, and the
rules of the script (no markup from text, no verdict word 'true')."""
import re
from pathlib import Path

import pytest

from askdb import web_spectrust
from test_web import client, post

STATIC = Path(web_spectrust.__file__).parent / "static"


def make(c):
    assert post(c, "/api/projects", {"name": "shop"}).status_code == 201


def test_the_page_is_a_page_of_its_own(tmp_path):
    with client(tmp_path) as c:
        page = c.get("/spec/trust?project=shop&doc=a:b")
        assert page.status_code == 200 and "spectrust.js" in page.text and "<style" not in page.text
        assert not re.search(r"<script(?![^>]*src=)", page.text) and ' style="' not in page.text
        assert "script-src 'self'" in page.headers["content-security-policy"]
    with client(tmp_path, signed_in=False) as c:
        assert c.get("/api/projects/shop/spec/trust", params={"doc": "a:b"}).status_code == 401  # the page holds no data


def test_the_report_says_that_nothing_ran_when_nothing_did(tmp_path):
    with client(tmp_path) as c:
        make(c)
        got = c.get("/api/projects/shop/spec/trust", params={"doc": "dp:spec.pdf"})
        assert got.status_code == 200 and got.json()["ran"] is False and got.json()["doc"]["path"] == "spec.pdf"
        assert c.get("/api/projects/shop/spec/trust", params={"doc": "nocolon"}).status_code == 400


def test_the_headline_always_says_no_human_check():
    raw = {"grades": {"A": 26, "B": 8, "C": 4, "-": 3}, "unresolved": [{}] * 37,
           "verifier": {"planted": 80, "caught": 71}, "roles": {"judge": "Y"}}
    line = web_spectrust.shaped(raw, "s", "p")["headline"]
    assert "절 41개 중 A 26 · B 8 · C 4 · 재지 못함 3" in line and "미해결 37건" in line
    assert "심은 오류 80개 중 71개 잡음" in line and line.endswith("사람 확인 없음")
    # a headline from elsewhere that leaves the words out is replaced
    assert web_spectrust.shaped({**raw, "headline": "검증됨"}, "s", "p")["headline"].endswith("사람 확인 없음")


def test_a_report_of_the_quiz_is_shaped(tmp_path, monkeypatch):
    class Fake:
        @staticmethod
        def report(project, doc):
            return {"grades": {"A": 1}, "sections": [{"id": "2.1", "title": "x", "cells": {}}], "junk": 1}
    monkeypatch.setattr(web_spectrust, "specquiz", Fake)
    with client(tmp_path) as c:
        make(c)
        got = c.get("/api/projects/shop/spec/trust", params={"doc": "dp:spec.pdf"}).json()
        assert got["ran"] and "junk" not in got and got["sections"][0]["id"] == "2.1"

        class Broken:
            @staticmethod
            def report(project, doc):
                raise RuntimeError("x")
        monkeypatch.setattr(web_spectrust, "specquiz", Broken)
        assert c.get("/api/projects/shop/spec/trust", params={"doc": "dp:spec.pdf"}).json()["ran"] is False


def test_learner_mode_is_kept_per_project(tmp_path):
    with client(tmp_path) as c:
        make(c)
        assert post(c, "/api/projects", {"name": "other"}).status_code == 201
        assert c.get("/api/projects/shop/spec/learner").json() == {"on": False}
        assert post(c, "/api/projects/shop/spec/learner", {"on": True}, method="PUT").json() == {"on": True}
        assert c.get("/api/projects/shop/spec/learner").json() == {"on": True}
        assert c.get("/api/projects/other/spec/learner").json() == {"on": False}


@pytest.mark.parametrize("name", ["spectrust.js", "spectrust.css"])
def test_the_files_follow_the_page_rules(name):
    text = (STATIC / name).read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", 'setAttribute("style"', ".cssText", "style="):
        assert banned not in text, banned
    for brand in ("Claude", "GPT", "OpenAI", "Gemini", "Codex"):
        assert brand not in text
    assert "참입니다" not in text and "검증됨" not in text and "정확함" not in text
    if name.endswith("js"):
        assert "사람 확인 없음" in text and "기계 검사" in text
