"""askdb/keepsession.py: storage, deletion and the decision rule (design-keep-session §4, §5, §9). No CLI."""
from __future__ import annotations

import ast
import json
import os
import stat
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from askdb import account, keepsession as ks, longctx

NOW = datetime(2026, 7, 1, 12, 0, 0)


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(account, "folder", lambda: tmp_path / "account")
    monkeypatch.setattr(ks, "on_drop", [])
    return tmp_path


@pytest.fixture
def project(tmp_path):
    (tmp_path / "project").mkdir()
    return tmp_path / "project"


def facts(**changed):
    base = {"app": ["1", "rules"], "cli": {"backend": "claude_code", "version": "2"}, "model": "m",
            "consent": {}, "data": [1], "scope": [], "tools": ["t"], "mode": "normal"}
    return ks.Facts(**{**base, **changed})


def pairs(*texts):
    out = []
    for text in texts:
        out += [{"role": "user", "content": f"q {text}"}, {"role": "assistant", "content": f"a {text}"}]
    return out


def transcript(tmp_path, session, name=None):
    path = tmp_path / "home" / f"cwd-{session[:8]}" / (name or f"{session}.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("company data")
    return path


def keep(project, tmp_path, unit_id="c1", history=None, now=NOW, **more):
    who = ks.Unit(str(project), "chat", unit_id, more.pop("role", "main"))
    session = str(uuid.uuid4())
    path = transcript(tmp_path, session)
    ks.run_dir(project, who)
    ks.record_turn(project, who, cli="claude_code", session=session, facts=more.pop("facts", facts()),
                   history=pairs("1") if history is None else history, files=[path], now=now, **more)
    return who, path


def decide(project, who, history=None, f=None, **more):
    return ks.decide(project, who, f or facts(), pairs("1") if history is None else history,
                     now=more.pop("now", NOW), **more)


def test_no_backends_import():
    tree = ast.parse(Path(ks.__file__).read_text(encoding="utf-8"))
    names = [a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names]
    assert not [n for n in names if "backends" in n]


def test_check():
    assert ks.check(None) == ks.check({}) == ks.DEFAULTS
    assert ks.check({"on": False, "days": 90, "idle_min": 0, "memory_mb": 512})["on"] is False
    for bad in ({"on": 1}, {"days": 0}, {"days": 91}, {"sessions": 501}, {"servers": 21}, {"servers": True},
                {"idle_min": 15}, {"memory_mb": 511}, {"memory_mb": 65537}, {"days": "7"}, {"x": 1}, []):
        with pytest.raises(ValueError):
            ks.check(bad)


def test_unit_context(project):
    assert ks.current() is None
    with ks.unit(project, "chat", "c1"):
        assert ks.current().key == ks.unit_key("chat", "c1")
        with ks.without():
            assert ks.current() is None
        assert ks.current() is not None
        with ks.unit(project, "chat", None):
            assert ks.current() is None
    assert ks.current() is None
    with pytest.raises(ValueError):
        ks.Unit(str(project), "chat", "c1", "sub-4").key


def test_modes_and_place(project, tmp_path):
    who, path = keep(project, tmp_path)
    where = ks.area(project)
    assert where.parent == tmp_path / "account" / "sessions" and len(where.name) == 16
    if os.name == "posix":  # Windows has no POSIX modes (folders report 0o777), access there follows the account's ACL
        for folder_ in (where.parent, where, where / who.key, ks.run_dir(project, who)):
            assert stat.S_IMODE(folder_.stat().st_mode) == 0o700
        assert stat.S_IMODE((where / ks.REGISTRY).stat().st_mode) == 0o600
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(where.glob("*.tmp"))


def test_resume_and_every_reason(project, tmp_path):
    who, path = keep(project, tmp_path)
    assert decide(project, who).kind == "resume"
    off = decide(project, who, setting={"on": False})
    assert (off.kind, off.reason) == ("oneshot", None)
    assert ks.decide(project, None, facts(), []).reason is None
    assert decide(project, who, text_mode=True, capable=False).reason == "SQL 답변 방식"
    assert decide(project, who, capable=False).reason == "이 버전은 이어가기 미지원"
    assert decide(project, ks.Unit(str(project), "chat", "new")).reason == "첫 질문"
    words = {"app": "askdb 업데이트", "cli": "프로그램 업데이트", "model": "연결·모델이 바뀜", "consent": "동의가 바뀜",
             "data": "자료가 바뀜", "scope": "범위가 바뀜", "tools": "도구가 바뀜", "mode": "답 방식이 바뀜"}
    for name, said in words.items():
        other = {"backend": "claude_code", "version": "3"} if name == "cli" else "other"
        plan = decide(project, who, f=facts(**{name: other}))
        assert (plan.kind, plan.reason) == ("start", said)
    assert decide(project, who, f=facts(cli={"backend": "codex"})).reason == "연결·모델이 바뀜"
    assert decide(project, who, f=facts(data=2, mode=3)).reason == "자료가 바뀜"
    edited = [{**pairs("1")[0], "content": "edited"}, pairs("1")[1]]
    for history in (edited, [], pairs("1", "cached")):
        assert decide(project, who, history=history).reason == "앞 대화가 바뀜"
    summary = longctx.summary_pair(4, "s")
    assert decide(project, who, history=summary).reason == "앞부분을 요약함"
    assert decide(project, who, window_chars=100).kind == "resume"
    path.unlink()
    assert decide(project, who).reason == "세션 파일 없음"


def test_size(project, tmp_path):
    who, _ = keep(project, tmp_path, chars=61)
    assert decide(project, who, window_chars=100).reason == "대화가 길어짐"
    assert decide(project, who, window_chars=200).kind == "resume"
    entry = ks.get(project, who)
    ks.put(project, who.key, {**entry, "turns": 20})
    assert decide(project, who).reason == "대화가 길어짐"
    assert decide(project, who, window_chars=200).kind == "resume"


@pytest.mark.parametrize("reason", ["앞 질문이 끝나지 않음", "답이 끊김", "프로그램이 대화를 줄임"])
def test_dirty(project, tmp_path, reason):
    who, _ = keep(project, tmp_path)
    ks.mark_dirty(project, who.key, reason, now=NOW)
    plan = decide(project, who)
    assert (plan.kind, plan.reason) == ("start", reason)


def test_dirty_first_turn_keeps_track_of_file(project, tmp_path):
    who = ks.Unit(str(project), "chat", "c1")
    ks.mark_dirty(project, who, "답이 끊김")
    assert ks.get(project, who) is None
    session = str(uuid.uuid4())
    path = transcript(tmp_path, session)
    ks.mark_dirty(project, who, "답이 끊김", cli="claude_code", session=session, files=[path])
    ks.drop(project, who)
    assert not path.exists()


def test_record_turn(project, tmp_path):
    who, path = keep(project, tmp_path, chars=10, sent=["a", "b"])
    session = ks.get(project, who)["session"]
    entry = ks.record_turn(project, who, cli="claude_code", session=session, facts=facts(),
                           history=pairs("1", "2"), sent=["b", *map(str, range(2005))], chars=5, now=NOW)
    assert (entry["turns"], entry["history"], entry["chars"], entry["files"]) == (2, 2, 15, [str(path)])
    assert len(entry["sent"]) == 2000 and entry["sent"][-1] == "2004"
    assert decide(project, who, history=pairs("1", "2")).kind == "resume"
    # a session started over a seeded history
    other, _ = keep(project, tmp_path, "c2", history=pairs("1", "2", "3"))
    assert ks.get(project, other)["turns"] == 1
    assert decide(project, other, history=pairs("1", "2", "3")).kind == "resume"


def test_project_object(project):
    from askdb.config import Project
    assert ks.area(Project(project)) == ks.area(project) == ks.area(str(project))


def test_two_chats_two_projects(project, tmp_path):
    second = tmp_path / "second"
    second.mkdir()
    a, pa = keep(project, tmp_path, "c1")
    b, pb = keep(project, tmp_path, "c2")
    c, pc = keep(second, tmp_path, "c1")
    sessions = {ks.get(project, a)["session"], ks.get(project, b)["session"], ks.get(second, c)["session"]}
    assert len(sessions) == 3 and ks.area(project) != ks.area(second)
    ks.drop_unit(project, "chat", "c1")
    assert not pa.exists() and pb.exists() and pc.exists()
    assert ks.get(project, b) and ks.get(second, c)


def test_drop_only_own_files(project, tmp_path):
    who, path = keep(project, tmp_path)
    session = ks.get(project, who)["session"]
    alike = transcript(tmp_path, session, f"{session}-other.jsonl")
    neighbour = transcript(tmp_path, session, f"{uuid.uuid4()}.jsonl")
    wrong = transcript(tmp_path, str(uuid.uuid4()))
    ks.put(project, who.key, {**ks.get(project, who), "files": [str(path), str(alike), str(wrong)]})
    told = []
    ks.on_drop.append(lambda root, key, reason: told.append((root, key, reason)))
    assert ks.drop(project, who, "r") == 1
    assert not path.exists() and alike.exists() and neighbour.exists() and wrong.exists()
    assert path.parent.is_dir()  # not empty
    assert not (ks.area(project) / who.key).exists() and ks.get(project, who) is None
    assert told == [(str(project.resolve()), who.key, "r")]


def test_drop_removes_empty_parent_only(project, tmp_path):
    who, path = keep(project, tmp_path)
    ks.drop(project, who)
    assert not path.parent.exists() and path.parent.parent.is_dir()


def test_empty_session_deletes_nothing(project, tmp_path):
    who, path = keep(project, tmp_path)
    ks.put(project, who.key, {**ks.get(project, who), "session": ""})
    ks.drop(project, who)
    assert path.exists()


def test_subs(project, tmp_path):
    main, pm = keep(project, tmp_path)
    sub, ps = keep(project, tmp_path, role="sub-1")
    assert sub.key == main.key + "#sub-1" and ks.run_dir(project, sub) != ks.run_dir(project, main)
    ks.drop_unit(project, "chat", "c1")
    assert ks.load(project) == {} and not pm.exists() and not ps.exists()
    main, pm = keep(project, tmp_path)
    sub, ps = keep(project, tmp_path, role="sub-2")
    assert ks.sweep(project, now=NOW + timedelta(minutes=59))["sessions"] == 0
    with ks.hold(project, sub):
        assert ks.sweep(project, now=NOW + timedelta(hours=2))["sessions"] == 0
    assert ks.sweep(project, now=NOW + timedelta(hours=2)) == {"sessions": 1, "files": 1}
    assert pm.exists() and not ps.exists()


def test_expiry_and_cap(project, tmp_path):
    old, po = keep(project, tmp_path, "old", now=NOW - timedelta(days=8))
    young, py = keep(project, tmp_path, "young", now=NOW - timedelta(days=6))
    assert decide(project, old).kind == "start"
    ks.sweep(project, now=NOW)
    assert not po.exists() and py.exists()
    made = [keep(project, tmp_path, f"n{i}", now=NOW - timedelta(hours=10 - i)) for i in range(4)]
    ks.sweep(project, {"sessions": 2}, now=NOW)
    assert set(ks.load(project)) == {made[2][0].key, made[3][0].key}
    assert not py.exists() and not made[0][1].exists() and made[3][1].exists()


def test_orphans(project, tmp_path):
    who, _ = keep(project, tmp_path)
    orphan = ks.run_dir(project, ks.unit_key("chat", "gone")).parent
    assert ks.sweep(project, now=NOW) and orphan.exists()  # may be a first turn running
    for path in (orphan, orphan / "run"):
        os.utime(path, (1, 1))
    ks.sweep(project, now=NOW)
    assert not orphan.exists() and (ks.area(project) / who.key).exists()


def test_rekey_keeps_folder(project, tmp_path):
    job, path = keep(project, tmp_path, "job")
    cwd = ks.run_dir(project, job)
    page = ks.Unit(str(project), "wiki", "page")
    ks.rekey(project, job, page)
    assert ks.get(project, job) is None and ks.get(project, page)["unit_id"] == "page"
    assert ks.run_dir(project, page) == cwd
    os.utime(cwd.parent, (1, 1))
    ks.sweep(project, now=NOW)
    assert cwd.exists() and path.exists()
    ks.drop(project, page)
    assert not cwd.exists() and not path.exists()


def test_clear_all_and_listing(project, tmp_path):
    second = tmp_path / "second"
    second.mkdir()
    _, a = keep(project, tmp_path, "c1", now=NOW - timedelta(days=1))
    _, b = keep(second, tmp_path, "c2")
    lost = ks.Unit(str(project), "chat", "lost")
    ks.record_turn(project, lost, cli="codex", session=str(uuid.uuid4()), facts=facts(), now=NOW)
    seen = ks.listing()
    assert seen["count"] == 3 and seen["bytes"] > 0 and seen["oldest"] == (NOW - timedelta(days=1)).isoformat()
    assert ks.clear_all() == {"sessions": 3, "files": 2, "missing": 1}
    assert not a.exists() and not b.exists() and ks.listing() == {"count": 0, "bytes": 0, "oldest": None}


def test_damaged_registry(project, tmp_path):
    keep(project, tmp_path)
    (ks.area(project) / ks.REGISTRY).write_text(json.dumps({"units": {"../x": {}}}))
    assert ks.load(project) == {}
    (ks.area(project) / ks.REGISTRY).write_text("{")
    assert ks.load(project) == {}
    with pytest.raises(ValueError):
        ks.drop(project, "../../x")


def test_diff_field():
    assert ks.diff_field(facts().parts(), facts().parts()) is None
    assert ks.diff_field(facts().parts(), facts(tools=1, mode=2).parts()) == "tools"


def test_dedupe_fenced_blocks_with_random_marks():
    def prompt(mark, tail="report 도구로 한 번 내세요."):
        return (f"규칙\n\n[요청] <<<{mark}\n짧게\n{mark}>>>\n"
                f"[고칠 글] <<<{mark}\n# 제목\n\n{'본문 ' * 1000}\n{mark}>>>\n{tail}")

    first, marks = ks.dedupe(prompt("a" * 12), [])
    assert first == prompt("a" * 12) and len(marks) == 1
    again, same = ks.dedupe(prompt("b" * 12), marks)
    assert same == marks and len(again) < 500 and "이미 보낸 것과 같습니다" in again
    assert f"[고칠 글] <<<{'b' * 12}\n" in again and f"\n{'b' * 12}>>>\n" in again
    assert again.endswith("report 도구로 한 번 내세요.")


def test_dedupe_keeps_first_block_and_last_line():
    big = "가" * 3000
    prompt = f"# 규칙\n{big}\n\n# 자료\n{big}b\n\n# 끝\n짧음\n{'z' * 3000}\n"
    _, marks = ks.dedupe(prompt, [])
    out, _ = ks.dedupe(prompt, marks)
    assert out.startswith(f"# 규칙\n{big}\n\n") and f"{big}b" not in out
    assert out.endswith("z" * 3000 + "\n") and '"# 자료 ' in out
    assert ks.dedupe(big, ["x"]) == (big, [])


def test_notes_unsent():
    kept, marks = ks.notes_unsent(["schema", "picture"], [])
    assert kept == ["schema", "picture"]
    assert ks.notes_unsent(["schema", "new"], marks)[0] == ["new"]


def test_words():
    assert ks.session_words("resume", turn=3, saved=12345) == "세션 이어서 (3번째, 보낸 글 −12,345자)"
    assert ks.session_words("start", "첫 질문") == "새 세션 (첫 질문)"
    assert ks.session_words("oneshot") == ""
    assert ks.RESUME_HEAD.count("\n") == 1
