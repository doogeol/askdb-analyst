"""askdb command line."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import sys
from pathlib import Path

from . import apps, backends, connections, direct, evals, hub_cli, location, mcp_args, osdep, sources
from .config import Project
from .db import QueryError, run_query


def prompt_lines():
    print("질문을 입력하세요 (빈 줄이면 종료)")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if not line:
            return
        yield line


def review(project: Project) -> None:
    """What a human still has to confirm."""
    queries = {
        "정의 문제": "SELECT content FROM agents.root WHERE section='problem' ORDER BY ord",
        "검수 안 된 지표": "SELECT name, status, error FROM agents.metrics WHERE status <> 'reviewed'",
        "추정 조인": "SELECT left_table||'.'||left_column, right_table||'.'||right_column, match_ratio "
                   "FROM agents.joins WHERE status = 'inferred'",
        "검수 안 된 테이블": "SELECT table_name, grain FROM agents.tables WHERE status <> 'reviewed'",
        "적재하지 않은 항목": "SELECT source, path, reason FROM agents.skipped",
    }
    for title, sql in queries.items():
        result = run_query(project.warehouse, sql, max_rows=50)
        print(f"\n## {title} ({len(result['rows'])}{'+' if result['truncated'] else ''})")
        for row in result["rows"]:
            print("  - " + " | ".join(str(v) for v in row if v is not None))
    print(f"\n확정하려면 {project.overrides} 에 status: reviewed 로 적고 다시 sync 하세요.")


def guide_command(project: Project, args) -> None:
    """`askdb wiki guide show|export|import`: the project's 위키 가이드 (no model is called)."""
    from . import wiki, wiki_guide

    try:
        if args.what == "show":
            guide = wiki_guide.load(project)
            if guide is None:
                print("가이드가 없습니다.")
                return
            outline = wiki_guide.load_outline(project, guide)
            print(f"가이드 {guide['version']}판 · {guide['name']} · {wiki_guide.TYPES[guide['type']][0]}")
            print(f"주제: {guide['subject']}")
            print(f"읽는 사람: {wiki_guide.ENUMS['audience'][guide['audience']][0]}"
                  + (f" · 개요 {len(outline['items'])}개 ({'닫힌' if outline['mode'] == 'closed' else '열린'} 개요)" if outline else " · 개요 없음"))
            for name, value in wiki_guide.hashes(guide).items():
                print(f"{name}: {value[:12]}")
        elif args.what == "export":
            text = wiki_guide.export_text(project)
            if args.out:
                Path(args.out).write_text(text, encoding="utf-8", newline="\n")
                print(f"{args.out} 에 저장했습니다.")
            else:
                print(text, end="")
        else:
            if not args.file:
                sys.exit("가져올 파일을 지정하세요.")
            guide, notices = wiki_guide.import_text(Path(args.file).read_bytes())
            for notice in notices:
                print(notice)
            if args.save:
                stored = wiki_guide.load(project)
                saved, _ = wiki_guide.save(project, guide, stored["version"] if stored else 0)
                print(f"저장했습니다 (가이드 {saved['version']}판).")
            else:
                print(f"읽을 수 있는 가이드입니다: {guide['name']} · {guide['subject']}. 저장하지 않았습니다 (--save 로 저장).")
    except (wiki.WikiError, wiki_guide.GuideError, OSError) as exc:
        sys.exit(str(exc))


def wiki_command(project: Project, args) -> None:
    from . import model, wiki, wiki_build

    if args.action == "guide":
        return guide_command(project, args)
    try:
        if args.action == "set":
            rel = args.path.removeprefix("wiki/")
            folder, _, name = rel.removesuffix(".md").partition("/")
            action = {"reviewed": "review", "draft": "unreview", "rejected": "reject"}[args.status]
            wiki.act(project, folder, name, action, None)
            wiki.index(project)
            print(f"{rel}: {args.status}")
            return
        wiki_build.refuse(project)
        if args.action == "plan":
            data = wiki_build.gather(project)
            found = wiki_build.plan(project, data)
            for item in wiki_build.scope(project, data):
                mark = "x" if item["selected"] else " "
                print(f"[{mark}] {item['source']}: 문서 {item['documents']}개")
            print(f"문서 {found['documents']}개 · 부분 {found['parts']}개 (이미 읽음 {found['cached']}) · "
                  f"모델 호출 약 {found['calls']}회. 아무것도 보내지 않았습니다.")
            return
        _, choice, _ = backends.current()
        given = {"sources": args.source, "minutes": args.minutes, "max_calls": args.max_calls}

        def emit(event: dict) -> None:
            print(" ".join(str(event[key]) for key in ("stage", "done", "total", "item") if event[key] != ""),
                  flush=True)

        result = asyncio.run(wiki_build.build(project, choice, given, emit))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("error"):
            sys.exit(result["error"])
    except (wiki.WikiError, backends.BackendError, model.Busy) as exc:
        sys.exit(str(exc))


@contextlib.contextmanager
def stoppable():
    """The server stops a job with SIGTERM (SIGBREAK on Windows): it raises `repo_sync.Stopped` in the
    main thread, so that the `finally` blocks run (git is started in its own session, the server's
    kill of the process group does not reach it). The old handlers come back afterwards."""
    from . import repo_sync

    def stop(signum, frame):
        raise repo_sync.Stopped()

    handled = {}
    for name in ("SIGBREAK",) if osdep.WINDOWS else ("SIGTERM",):
        number = getattr(signal, name, None)
        if number is not None:
            with contextlib.suppress(ValueError):  # not the main thread
                handled[number] = signal.signal(number, stop)
    try:
        yield
    finally:
        for number, old in handled.items():
            with contextlib.suppress(ValueError, TypeError):
                signal.signal(number, old)


def repo_command(project: Project, args) -> None:
    from . import repo_sync

    entry = next((s for s in project.load().get("sources", []) if s.get("name") == args.source), None)
    if entry is None:
        sys.exit(f"자료를 찾지 못했습니다: {args.source}")

    def emit(event: dict) -> None:
        print(json.dumps({"stage": "repo", **event}, ensure_ascii=False), flush=True)

    try:
        with stoppable():  # the job writes "stopped" and exits
            stats = repo_sync.run(project, entry, progress=emit if args.progress else None, reset=args.reset)
    except repo_sync.Stopped:
        sys.exit(repo_sync.STOPPED)
    except (repo_sync.Busy, repo_sync.NeedsReset, ValueError) as exc:
        sys.exit(str(exc))
    except repo_sync.JobError as exc:
        sys.exit(exc.message)  # the classified sentence only: never git's own text
    if args.progress:
        print(json.dumps({"stage": "done", "stats": stats}, ensure_ascii=False), flush=True)
    else:
        print(json.dumps(stats, ensure_ascii=False, indent=2))


def minutes(text: str) -> int:
    value = int(text)
    if not 5 <= value <= 600:
        raise argparse.ArgumentTypeError("5에서 600 사이의 분이어야 합니다.")
    return value


def request_of(args) -> dict | None:
    """`--connection NAME [--model M] [--effort E]` as the request of `connections.resolve`; exit 2 when it names nothing."""
    name = getattr(args, "connection", None)
    if not name:
        if args.model or args.effort:
            sys.exit("--model 과 --effort 는 --connection 과 함께 씁니다.")
        return None
    id = connections.find(backends.load_settings()[0], name)
    if id is None:
        print(f"알 수 없는 연결입니다: {name}. askdb connections 로 목록을 보세요.", file=sys.stderr)
        sys.exit(2)
    if (args.model or args.effort) and (id == "claude_api" or id in apps.ADAPTERS):
        print("이 연결은 설정의 모델과 추론 강도만 씁니다.", file=sys.stderr)
        sys.exit(2)
    return {"connection": id, "model": args.model or None, "effort": args.effort or None}


def settings_command(backend: str | None, model: str | None) -> None:
    try:
        changes = {}
        if backend is not None:
            changes["backend"] = None if backend == "none" else backend
        if model is not None:
            settings, _ = backends.load_settings()
            target = backends.choose({**settings, **changes}).backend
            if target is None:
                sys.exit("모델을 지정할 연결 방식이 없습니다. --backend 를 함께 지정하세요.")
            changes[target] = {"model": model}
        if changes:
            backends.update_settings(changes)
        print(backends.describe_settings())
        if len(on := connections.enabled_ids(backends.load_settings()[0])) > 1:  # one connection: the output is what it was
            print("켜진 연결: " + ", ".join(on))
    except (ValueError, backends.BackendError) as exc:
        sys.exit(str(exc))


def data_show(as_json: bool) -> None:
    place = location.resolve(None, osdep.frozen())
    data, error = location.read()
    default = location.default_workspace(osdep.frozen())
    backup = data["backup"]["folder"] or str(place.path / "_backups")
    if as_json:
        print(json.dumps({"workspace": str(place.path), "origin": place.origin, "how": place.how, "state": place.state,
                          "problem": place.detail.get("problem"), "default": str(default), "backup_folder": backup,
                          "keep": data["backup"]["keep"], "previous": data["previous"], "move": data["move"],
                          "error": error}, ensure_ascii=False, indent=2))
        return
    tilde = backends.tilde
    print(f"저장 위치: {tilde(str(place.path))}\n지정 방식: {place.how}")
    if not place.usable:
        print(f"상태: 사용할 수 없음 ({place.state}) {place.detail.get('problem') or place.detail.get('to') or ''}".rstrip())
    print(f"기본 위치: {tilde(str(default))}\n백업 폴더: {tilde(backup)}")
    if data["previous"]:
        print(f"이전 위치: {tilde(str(data['previous'].get('path')))}")
    if data["move"]:
        print(f"끝나지 않은 이동: {tilde(str(data['move'].get('from')))} -> {tilde(str(data['move'].get('to')))}")
    if error:
        print(error)


def data_set_backup(folder: str | None, backup_default: bool, keep: int | None) -> None:
    """`data set --backup-folder <폴더> | --backup-default [--keep N]`: through the same check as the
    screen. It is per computer and read afresh by a running askdb, so no lock is taken."""
    current = location.resolve(None, osdep.frozen())
    where = current.path if current.usable and current.path.is_dir() else None
    path = (None if backup_default else os.path.abspath(os.path.expanduser(folder)) if folder
            else location.UNCHANGED)  # `--keep` alone leaves the folder
    try:
        report, saved = location.set_backup(path, keep, where)
    except (ValueError, location.LocationError) as exc:
        sys.exit(str(exc))
    if saved is None:
        for item in report["problems"]:
            print(f"안 됩니다: {item['text']}")
        sys.exit(1)
    for item in (report or {"warnings": []})["warnings"]:
        print(f"- {item['text']}")
    shown = backends.tilde(saved["folder"]) if saved["folder"] else f"{backends.tilde(str(current.path))}{os.sep}_backups (기본)"
    print(f"백업 폴더: {shown}\n자동 백업은 최근 {saved['keep']}개를 남깁니다.\n"
          "지금 있는 백업은 옮기지 않습니다. 이전 폴더에 그대로 있습니다.")


def data_set(folder: str | None, use_default: bool, yes: bool, backup_folder: str | None = None,
             backup_default: bool = False, keep: int | None = None) -> None:
    if backup_folder or backup_default or keep is not None:
        if folder or use_default or (backup_folder and backup_default):
            sys.exit("백업 폴더 설정은 저장 위치 인자와 함께 쓸 수 없습니다. --backup-folder 와 --backup-default 도 하나만 쓰세요.")
        return data_set_backup(backup_folder, backup_default, keep)
    if bool(folder) == use_default:
        sys.exit("저장 위치로 쓸 폴더를 하나 지정하거나 --default 를 쓰세요.")
    current = location.resolve(None, osdep.frozen())
    handle = None
    if current.usable and current.path.is_dir():  # the running askdb holds this; changing it under it is refused
        try:
            handle = location.hold(current.path)
        except location.Held:
            sys.exit("askdb가 실행 중입니다. 끄고 다시 실행하세요.")
    try:
        if use_default:
            location.use_default(current.path if current.origin == "saved" else None)
            print(f"기본 위치로 바꿨습니다: {backends.tilde(str(location.default_workspace(osdep.frozen())))}")
        else:
            # A terminal user types a path relative to the current folder; `check` wants a whole one.
            report = location.check(os.path.abspath(os.path.expanduser(folder)), "use",
                                    current.path if current.path.is_dir() else None, create=True)
            for item in report["problems"]:
                print(f"안 됩니다: {item['text']}")
            if report["problems"]:
                if report["suggestion"]:
                    print(f"제안: {backends.tilde(report['suggestion'])}")
                sys.exit(1)
            asked = [item for item in report["warnings"] if not item["info"]]
            for item in report["warnings"]:
                print(f"{'!' if not item['info'] else '-'} {item['text']}")
            if asked and not yes:
                if not sys.stdin.isatty() or input("위 내용을 알고 계속할까요? [y/N] ").strip().lower() != "y":
                    sys.exit("경고를 확인하지 않아 중단합니다. 확인했다면 --yes 를 붙여 다시 실행하세요.")
            where = Path(report["path"])
            place = location.prepare(location.Place(where, "saved", "new" if not where.exists() else "ok"))
            location.remember(place.path, place.id)
            print(f"저장 위치를 바꿨습니다: {backends.tilde(str(place.path))}\n"
                  "지금 데이터는 옮기지 않았습니다. 다음에 askdb 를 실행할 때부터 이 폴더를 씁니다.")
        pinned = os.environ.get("ASKDB_DATA_DIR", "").strip()
        if pinned:
            print(f"환경 변수 ASKDB_DATA_DIR 가 설정되어 있어, askdb 를 실행하면 그 값이 먼저 쓰입니다: {backends.tilde(pinned)}")
    except location.LocationError as exc:
        sys.exit(str(exc))
    finally:
        if handle is not None:
            location.release(handle)


RUNNING = "askdb가 실행 중입니다. 끄고 다시 실행하세요."
PROGRESS_EVERY = 2.0  # seconds between two progress lines in one phase
PHASES = {"preflight": "확인", "copying": "복사", "verifying": "대조", "switching": "전환"}


def hold_workspace(folder: Path):
    """The `.askdb.lock` of the current workspace for the length of a command; None when there is no folder."""
    if not folder.is_dir():
        return None
    try:
        return location.hold(folder)
    except location.Held:
        sys.exit(RUNNING)


def progress_line(state: dict) -> str:
    text = PHASES.get(state["phase"], state["phase"])
    if state["phase"] in ("copying", "verifying") and state["files"]:
        text += (f" {state['files_done']:,} / {state['files']:,}개 · "
                 f"{location.size(state['bytes_done'])} / {location.size(state['bytes'])}")
    if state.get("current"):
        text += f" · {state['current']}"
    return text


class Progress(dict):
    """The state `move.run` fills; prints one line whenever the phase changes."""

    shown = None

    def note(self) -> None:
        if self["phase"] != self.shown and self["phase"] in PHASES:
            self.shown = self["phase"]
            print(progress_line(self), flush=True)

    def __setitem__(self, key, value) -> None:
        super().__setitem__(key, value)
        if key == "phase":
            self.note()

    def update(self, *args, **fields) -> None:
        super().update(*args, **fields)
        self.note()


def data_move(folder: str, skip_derived: bool, yes: bool) -> None:
    import threading
    import time

    from . import move

    if os.environ.get("ASKDB_DATA_DIR", "").strip():
        sys.exit("환경 변수 ASKDB_DATA_DIR 로 저장 위치가 지정되어 있어 옮길 수 없습니다. 환경 변수를 지운 뒤 다시 실행하세요.")
    current = location.resolve(None, osdep.frozen())
    if not current.usable or not current.path.is_dir():
        sys.exit(f"지금 저장 위치를 쓸 수 없어 옮길 수 없습니다 ({current.state}). `askdb data recover` 를 확인하세요.")
    handle = hold_workspace(current.path)
    locks = None
    try:
        found = move.plan(current.path, skip_derived)
        print(f"옮길 것: 파일 {len(found.files):,}개, {location.size(found.bytes)}")
        wanted = os.path.abspath(os.path.expanduser(folder))
        report = location.check(wanted, "move", current.path, False, found.bytes)
        for item in report["problems"]:
            print(f"안 됩니다: {item['text']}")
        if report["problems"]:
            if report["suggestion"]:
                print(f"제안: {backends.tilde(report['suggestion'])}")
            sys.exit(1)
        asked = [item for item in report["warnings"] if not item["info"]]
        for item in report["warnings"]:
            print(f"{'!' if not item['info'] else '-'} {item['text']}")
        if asked and not yes:
            if not sys.stdin.isatty() or input("위 내용을 알고 계속할까요? [y/N] ").strip().lower() != "y":
                sys.exit("경고를 확인하지 않아 중단합니다. 확인했다면 --yes 를 붙여 다시 실행하세요.")
        missing = not os.path.lexists(wanted)
        report = location.check(wanted, "move", current.path, True, found.bytes)  # now the missing level is made
        if missing and not report["problems"] and os.path.isdir(report["path"]):
            with contextlib.suppress(OSError):
                os.rmdir(report["path"])  # made only for the probe: `move.begin` makes it again, and so a rollback may remove it
        for item in report["problems"]:
            print(f"안 됩니다: {item['text']}")
        if report["problems"]:
            sys.exit(1)
        try:
            locks = move.hold_projects(current.path)
        except move.MoveError as exc:
            sys.exit(exc.message)
        state, cancel = Progress(move.new_state()), threading.Event()
        worker = threading.Thread(target=move.run, args=(current.path, Path(report["path"]), skip_derived, state, cancel),
                                  name="askdb-move", daemon=True)
        worker.start()
        when = time.monotonic()
        while worker.is_alive():
            try:
                worker.join(0.25)
            except KeyboardInterrupt:
                cancel.set()
                print("취소하는 중입니다. 기다려 주세요.", flush=True)
                continue
            now = time.monotonic()
            if now - when >= PROGRESS_EVERY:  # the line of a phase change was printed by `Progress`
                when = now
                print(progress_line(state), flush=True)
        worker.join()
    finally:
        if locks is not None:
            locks.close()
        if handle is not None:
            location.release(handle)
    for line in state["report"].get("warnings", []):
        print(f"! {line}")
    if state["phase"] == "done":
        print(f"옮겼습니다. 새 위치: {backends.tilde(state['to'])}\n"
              f"파일 {state['files']:,}개를 대조했습니다. 이전 폴더는 그대로 있습니다: {backends.tilde(state['from'])}\n"
              "새 위치에서 확인한 뒤 지울 수 있습니다. 바로가기나 스크립트에 폴더를 적어 두었다면 새 위치로 바꾸세요.")
        return
    if state["phase"] not in ("failed", "cancelled"):  # the worker died without an answer
        sys.exit("옮기다가 멈췄습니다. `askdb data recover` 로 끝나지 않은 이동을 확인하세요.")
    if location.tombstone(Path(state["from"])) is not None:  # past the point of no return: the next start finishes
        sys.exit(f"{state['error'] or ''} `askdb data show` 로 확인하세요.".strip())
    print(f"옮기지 못했습니다. 원래 위치 그대로입니다. {state['error'] or ''}".rstrip())
    cleanup = state["cleanup"]
    if cleanup is not None:
        if cleanup["ok"]:
            print("새 위치에 복사하던 파일은 지웠습니다.")
        else:
            print(f"지우지 못한 파일이 있습니다: {', '.join(cleanup['left'])}")
    sys.exit(1)


def data_recover(rollback: bool, revive: str | None) -> None:
    from . import move

    current = location.resolve(None, osdep.frozen())
    handle = hold_workspace(current.path)
    try:
        pending = move.recover(holding=True)
        if pending is None:
            print("끝나지 않은 이동이 없습니다.")
            return
        if pending["state"] == "incoming":
            there = pending["move"]
            print(f"옮기다가 끝나지 않았습니다: {backends.tilde(there['from'])} -> {backends.tilde(there['to'])}")
            if not rollback:
                sys.exit("취소하고 원래대로 되돌리려면 `askdb data recover --rollback` 을 실행하세요.")
            result = move.rollback(Path(there["to"]), there["id"])
            print("취소하고 원래대로 되돌렸습니다." + ("" if result["ok"] else
                                                      f" 지우지 못한 파일이 있습니다: {', '.join(result['left'])}"))
            if not result["ok"]:
                sys.exit(1)
            return
        print(f"옮긴 위치를 찾을 수 없습니다: {backends.tilde(pending['to'])}")
        if not revive:
            sys.exit(f"이전 위치로 되돌리려면 `askdb data recover --revive {pending['path']}` 를 실행하세요.")
        report = location.check(os.path.abspath(os.path.expanduser(revive)), "scan", None)
        if report["problems"]:
            sys.exit(report["problems"][0]["text"])
        if os.path.normcase(report["path"]) != os.path.normcase(str(Path(pending["path"]).resolve())):
            sys.exit(f"되돌릴 수 있는 폴더는 {pending['path']} 입니다.")
        try:
            move.revive(Path(report["path"]))
        except (move.MoveError, location.LocationError) as exc:
            sys.exit(getattr(exc, "message", str(exc)))
        print(f"이전 위치로 되돌렸습니다: {backends.tilde(report['path'])}")
    finally:
        if handle is not None:
            location.release(handle)


def data_command(args) -> None:
    if args.action == "show":
        data_show(args.json)
    elif args.action == "move":
        data_move(args.folder, args.skip_derived, args.yes)
    elif args.action == "recover":
        data_recover(args.rollback, args.revive)
    else:
        data_set(args.folder, args.default, args.yes, args.backup_folder, args.backup_default, args.keep)


def account_show(as_json: bool) -> None:
    """`askdb account show`: the account folder, what each file holds, the projects' place."""
    from . import account

    place = location.resolve(None, osdep.frozen())
    found = account.report(place.path if place.usable else None)
    if as_json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return
    print(f"설정 폴더: {found['folder']}" + (" (환경 변수 ASKDB_CONFIG_DIR)" if found["origin"] == "env" else ""))
    print("쓰기: " + ("됩니다" if found["writable"] else f"안 됩니다 ({found['write_error']})"))
    for item in found["files"] + found["logs"]:
        print(f"  {item['name']:<16} {'있음' if item['exists'] else '없음':<3} {item['holds']}")
    for item in found["warnings"]:
        print(f"- {item['text']}")
    print(f"프로젝트 저장 위치: {place.path} ({place.how})\n프로젝트의 설정(project.yaml 등)은 각 프로젝트 폴더에 있습니다.")


def _passphrase(confirm: bool) -> str:
    import getpass

    first = getpass.getpass("비밀 저장소 암호 (8자 이상, 화면에 보이지 않음): ")
    if confirm and getpass.getpass("한 번 더: ") != first:
        sys.exit("두 암호가 다릅니다.")
    return first


def account_backup(folder: str | None, with_vault: bool) -> None:
    from . import backup, prefsbackup

    if folder:
        target = Path(os.path.abspath(os.path.expanduser(folder)))
        report = location.check(str(target), "backup", None)
        if report["problems"]:
            sys.exit(f"안 됩니다: {report['problems'][0]['text']}")
    else:
        place = location.resolve(None, osdep.frozen())
        if not place.usable:
            sys.exit("저장 위치를 열 수 없어 백업 폴더를 정할 수 없습니다. --folder 로 지정하세요.")
        places = backup.place(place.path)
        target = places.main if places.custom and places.readable and places.main.is_dir() else places.spool
    secret = _passphrase(True) if with_vault else None
    try:
        made = prefsbackup.create(target, with_vault, secret)
    except (prefsbackup.ArchiveError, OSError) as exc:
        sys.exit(f"설정 백업을 만들지 못했습니다: {exc}")
    print(f"설정 백업을 만들었습니다: {made}")
    print("API 키(비밀 저장소)는 " + ("암호로 잠가 넣었습니다." if with_vault else "넣지 않았습니다. 넣으려면 --with-vault 를 쓰세요."))


def account_restore(file: str, apply_location: bool, with_vault: bool, yes: bool) -> None:
    from . import prefsbackup

    path = Path(os.path.abspath(os.path.expanduser(file)))
    try:
        shown = prefsbackup.preview(path, apply_location)
    except prefsbackup.ArchiveError as exc:
        sys.exit(str(exc))
    print(f"설정 백업: {path.name} (askdb {shown['app_version']}, {shown['created_at']}, "
          f"{'이 PC에서 만든 것' if shown['same_pc'] else '다른 PC에서 만든 것'})")
    for item in shown["changes"]:
        keys = item["added"] + item["changed"] + item["removed"]
        word = {"new": "새로 만듦", "same": "바뀌는 것 없음", "changed": f"바뀜: {', '.join(keys[:12])}"}[item["state"]]
        print(f"  {item['name']}: {word}")
    for words in shown["cleared"]:
        print(f"  다시 동의 필요: {words}")
    for item in shown["paths_cleared"]:
        print(f"  이 PC에 없는 프로그램 경로라 비웁니다: {item['connection']} {item['path']}")
    where = shown["location"]
    if where:
        print(f"  저장 위치: 백업 {where['archive'] or '기본 위치'} / 지금 {where['here'] or '기본 위치'} -> "
              + ("백업의 것으로 바꿉니다 (다시 시작하면 적용)" if apply_location else "지금 것을 그대로 둡니다 (바꾸려면 --apply-location)"))
    secret = None
    if shown["has_vault"]:
        if with_vault:
            secret = _passphrase(False)
        else:
            print("  비밀 저장소(API 키)는 복원하지 않습니다. 복원하려면 --with-vault 를 쓰세요.")
    if not yes and (not sys.stdin.isatty() or input("이대로 복원할까요? [y/N] ").strip().lower() != "y"):
        sys.exit("복원하지 않았습니다. 확인했다면 --yes 를 붙여 다시 실행하세요.")
    try:
        done = prefsbackup.restore(path, apply_location, secret)
    except prefsbackup.ArchiveError as exc:
        sys.exit(str(exc))
    print(f"복원했습니다. 이전 설정의 사본: {done['safety']}")


def account_legacy(args) -> None:
    from . import legacy

    place = location.resolve(None, osdep.frozen())
    current = place.path if place.usable else None
    found = legacy.scan(current, place.pinned)
    if not (args.import_projects or args.import_settings or args.dismiss):
        if not found["offer"]:
            print("이전 위치에서 찾은 설정이나 프로젝트가 없습니다.")
        for item in found["projects"]:
            print(f"프로젝트 {item['count']}개 ({item['modified'] or '?'}): {item['path']}  {', '.join(item['projects'][:10])}")
        for item in found["settings"]:
            print(f"설정 ({item['modified'] or '?'}): {item['path']}  {', '.join(f['name'] for f in item['files'])}")
        return
    try:
        if args.dismiss:
            for kind in ("projects", "settings"):
                with contextlib.suppress(legacy.LegacyError):
                    legacy.dismiss(legacy.find(kind, args.dismiss, current, place.pinned)["path"])
                    print("다시 묻지 않습니다.")
                    return
            sys.exit("찾은 이전 위치가 아닙니다.")
        if args.import_settings:
            item = legacy.find("settings", args.import_settings, current, place.pinned)
            result = legacy.import_settings(Path(item["path"]), args.replace)
            print(f"가져온 설정 파일: {', '.join(result['copied']) or '없음'}")
            for kept in result["kept"]:
                print(f"  그대로 둔 것: {kept['name']} ({kept['why']})")
            return
        if current is None:
            sys.exit("저장 위치를 열 수 없어 프로젝트를 가져올 수 없습니다.")
        item = legacy.find("projects", args.import_projects, current, place.pinned)
        try:
            handle = location.hold(current)
        except location.Held:
            sys.exit("askdb가 실행 중입니다. 화면의 설정 › 저장 위치에서 가져오거나, 끄고 다시 실행하세요.")
        try:
            result = legacy.import_projects(Path(item["path"]), current)
        finally:
            location.release(handle)
        print(f"가져온 프로젝트: {', '.join(result['copied']) or '없음'}")
        for skipped in result["skipped"]:
            print(f"  건너뜀: {skipped['name']} ({skipped['why']})")
    except legacy.LegacyError as exc:
        sys.exit(str(exc))


def export_command(project: Project, args) -> None:
    """`askdb export <프로젝트> <폴더>`: a project bundle in `folder` (design §7.1). The folder passes
    `location.check` with the purpose "export" here and once more inside `backup.create`."""
    from . import backup

    if not project.config_path.is_file():
        sys.exit(f"프로젝트가 아닙니다: {project.root}")
    report = location.check(os.path.abspath(os.path.expanduser(args.folder)), "export", project.root.parent)
    for item in report["problems"]:
        print(f"안 됩니다: {item['text']}")
    if report["problems"]:
        sys.exit(1)
    options = {name for name in backup.EXPORT_OPTIONS if not getattr(args, f"no_{name}")}
    try:
        path = backup.create(project, "export", args.reports, options, Path(report["path"]))
    except (backup.BackupError, OSError) as exc:
        sys.exit(f"내보내지 못했습니다. {backup.describe(exc)}")
    print(f"내보냈습니다: {backends.tilde(str(path))} ({location.size(path.stat().st_size)})")
    print("API 키와 AI 연결 설정은 들어가지 않습니다. 새 PC에서 다시 연결하세요.\n"
          "폴더 자료는 원본이 들어가지 않습니다. 새 PC에서 폴더를 다시 연결합니다.")


def import_command(args) -> None:
    """`askdb import <zip 파일> --name <새 이름> [작업 공간]`: a backup or bundle becomes a new project.
    The zip's folder is read through `location.check` (purpose "scan") and the file is taken from its
    listing, as the screen does; nothing here joins a name into a path."""
    from . import backup

    given = Path(os.path.abspath(os.path.expanduser(args.zip)))
    report = location.check(str(given.parent), "scan", None)
    if report["problems"]:
        sys.exit(report["problems"][0]["text"])
    folder = Path(report["path"])
    place = location.resolve(Path(args.workspace) if args.workspace else None, osdep.frozen())
    if not place.usable:
        sys.exit(f"이 작업 공간을 쓸 수 없습니다 ({place.state}) {place.detail.get('problem') or place.detail.get('to') or ''}".rstrip())
    from . import projname

    try:
        if not any(item["file"] == given.name for item, _ in backup.scan(folder)):
            sys.exit(f"이 폴더에서 askdb 백업 파일을 찾지 못했습니다: {given.name} (파일 이름은 만든 그대로 두세요)")
        place = location.prepare(place)
        # `--name` is the display name (spaces allowed); the folder gets an id made from it
        titles = [projname.title_of(place.path / n) for n in location.projects(place.path)]
        name, title = projname.resolve_new(args.name, place.path, titles)
        listed = backup.restore(place.path, given.name, name, folder, title)
    except projname.BadName as exc:
        sys.exit(f"가져오지 못했습니다. {exc}")
    except (backup.BackupError, OSError) as exc:
        sys.exit(f"가져오지 못했습니다. {backup.describe(exc)}")
    print(f"가져왔습니다: {title} ({backends.tilde(str(place.path / name))})")
    if listed:
        print(f"폴더 자료 {listed}개를 이 PC의 폴더에 연결하세요. 화면의 자료에서 `자료 폴더 다시 연결`을 여세요.")
    else:
        print("동기화하면 질문할 수 있습니다.")


def main(argv: list[str] | None = None) -> None:
    if (sys.argv[1:] if argv is None else argv)[:1] == ["embed-worker"]:  # the child of 의미 검색 (vectors.py)
        from . import vectors

        sys.exit(vectors.worker_main())
    osdep.utf8_output()
    parser = argparse.ArgumentParser(prog="askdb", description="폴더·GitHub 저장소를 대상으로 한 AI 데이터 분석")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("project", help="프로젝트 폴더")
        return p

    command("init", "새 프로젝트 만들기")
    p = command("add", "대상 추가: 로컬 폴더, GitHub 저장소 또는 웹사이트")
    p.add_argument("target")
    p.add_argument("--name")
    p.add_argument("--exclude", action="append", help="제외할 파일 패턴(반복 가능)")
    p.add_argument("--include", action="append", help="이 패턴의 파일만 적재(반복 가능)")
    p.add_argument("--no-verify", action="store_true", help="GitHub 저장소·웹사이트 접근 확인 생략")
    p.add_argument("--no-analytics", action="store_true",
                   help="저장소의 기본 브랜치만 읽기 (모든 브랜치·전체 이력 분석을 켜지 않음)")
    pages = p.add_mutually_exclusive_group()
    pages.add_argument("--max-pages", type=int, help="웹사이트에서 모을 최대 페이지 수 (1~500, 기본 50)")
    pages.add_argument("--single", dest="max_pages", action="store_const", const=1, help="웹사이트의 이 페이지만")
    p.add_argument("--render", choices=("auto", "always"),
                   help="JavaScript로 그리는 페이지를 이 PC의 Edge/Chrome으로 읽기 (auto: 본문이 없을 때만, "
                        "always: 항상). 사이트의 스크립트가 임시 브라우저 프로필에서 실행되는 데 동의한다는 뜻입니다")
    p.add_argument("--render-host", action="append", default=[], metavar="HOST",
                   help="--render 에서 페이지가 더 접속해도 되는 호스트 (반복 가능, *.example.com 형식 가능)")
    p = command("sync", "대상을 웨어하우스로 복제·정제")
    p.add_argument("--no-pull", action="store_true")
    p.add_argument("--source", action="append", help="지정한 자료만 동기화 (자료 이름, 여러 번 지정 가능)")
    p.add_argument("--quick", action="store_true",
                   help="새로 올린 파일만 빠르게 읽기 (가능하지 않으면 전체 동기화, pull 없음)")
    p.add_argument("--full", action="store_true", help="전체 다시 만들기: 바뀌지 않은 파일도 처음부터 다시 읽기")
    p.add_argument("--strict", action="store_true", help="정의 문제가 있으면 기존 웨어하우스 유지")
    p.add_argument("--progress", action="store_true", help="진행 상황을 한 줄에 JSON 하나씩 출력")
    p.add_argument("--swap-gate", action="store_true",
                   help="새 웨어하우스로 바꾸기 전에 swap_wait 를 출력하고 표준 입력 한 줄을 기다림 (서버용)")
    p.add_argument("--keep-if-source-fails", action="store_true", help="실패한 소스가 있으면 기존 웨어하우스 유지")
    p.add_argument("--only", action="append", default=[], metavar="NAME",
                   help="이 자료만 새로 받기 (반복 가능). 나머지는 가진 사본을 그대로 씁니다")
    p.add_argument("--outlook-close", choices=("auto", "manual"), help=argparse.SUPPRESS)
    p.add_argument("--only-changed", action="store_true",
                   help="바뀐 저장소만 새로 받기. --only 와 함께 쓰면 고른 자료는 언제나 받습니다")
    p.add_argument("--publish", action="store_true",
                   help="저장소 분석 자료의 새 스냅샷을 웨어하우스에 반영(전체 빌드 없음)")
    p = command("repo", "저장소 분석 자료 받기(모든 브랜치·전체 이력)")
    p.add_argument("--source", required=True, help="project.yaml 의 자료 이름")
    p.add_argument("--progress", action="store_true", help="진행 상황을 한 줄에 JSON 하나씩 출력")
    p.add_argument("--reset", action="store_true", help="설정이 바뀐 경우 캐시를 지우고 다시 받기")
    command("review", "사람이 검수할 항목 보기")
    p = command("sql", "읽기 전용 SQL 실행")
    p.add_argument("query")
    p = command("ask", "한 번 질문")
    p.add_argument("question")
    chat = command("chat", "대화형 질문")
    for each in (p, chat):
        each.add_argument("--connection", metavar="NAME", help="이 질문에 쓸 AI 연결 (id 또는 설정에서 붙인 이름). 쓸 수 없으면 바꾸지 않고 멈춥니다")
        each.add_argument("--model", help="--connection 의 모델 ID")
        each.add_argument("--effort", help="--connection 의 추론 강도")
    sub.add_parser("connections", help="AI 연결 목록: 상태, 기본, 동시 처리 수")
    p = command("research", "딥리서치: 넓은 질문을 하위 질문으로 나눠 조사하고 출처를 단 보고서(report.md) 쓰기")
    p.add_argument("question", nargs="?", help="조사할 질문 (--resume 이면 생략)")
    p.add_argument("--scope", help="조사할 곳: docs,wiki,web,sql 중 쉼표로")
    p.add_argument("--yes", action="store_true", help="되묻기와 계획 확인 없이 바로 진행")
    p.add_argument("--resume", metavar="ID", help="멈춘 조사를 이어서 하기")
    p.add_argument("--out", metavar="FILE", help="보고서를 이 파일로도 복사")
    p = command("mcp", "MCP 서버(stdio) 실행")
    mcp_args.add_arguments(p)
    p = command("eval", "평가 셋 실행")
    p.add_argument("--gold-only", action="store_true", help="모델 호출 없이 정답 SQL만 확인")
    p.add_argument("--repeat", type=int, default=1)
    actions = sub.add_parser("wiki", help="문서에서 위키 만들기").add_subparsers(dest="action", required=True)
    for action, help_text in (("plan", "읽을 문서와 필요한 모델 호출 수 (아무것도 보내지 않음)"),
                              ("build", "위키 만들기"), ("set", "문서의 상태 바꾸기")):
        p = actions.add_parser(action, help=help_text)
        p.add_argument("project", help="프로젝트 폴더")
        if action == "build":
            p.add_argument("--minutes", type=minutes, help="시간 한도 (5~600, 없으면 끝까지)")
            p.add_argument("--max-calls", type=int, help="모델 호출 한도 (0 이면 캐시로 파일·색인만 다시 만듦)")
            p.add_argument("--source", action="append", help="이 자료만 읽기 (반복 가능)")
        if action == "set":
            p.add_argument("path", help="wiki 아래의 경로, 예: terms/순매출.md (MDX 노트는 .mdx)")
            p.add_argument("status", choices=["reviewed", "draft", "rejected"])
    p = actions.add_parser("guide", help="위키 가이드 보기·내보내기·가져오기")
    p.add_argument("what", choices=["show", "export", "import"])
    p.add_argument("project", help="프로젝트 폴더")
    p.add_argument("file", nargs="?", help="import: 가져올 YAML 파일")
    p.add_argument("--out", help="export: 이 파일에 쓰기 (없으면 화면에)")
    p.add_argument("--save", action="store_true", help="import: 확인한 가이드를 저장")
    p = sub.add_parser("web", help="웹 화면 실행 (이 컴퓨터에서만 접속)")
    p.add_argument("workspace", nargs="?", default=None,
                   help="프로젝트들의 상위 폴더 (없으면 설정에서 고른 위치, 그것도 없으면 기본 위치)")
    p.add_argument("--port", type=int, default=None,
                   help="먼저 써 볼 포트 (없으면 이 저장 위치가 지난번에 쓴 포트, 처음이면 기본값). 쓰고 있으면 다음 빈 포트")
    p.add_argument("--no-open", action="store_true", help="브라우저를 열지 않음")
    p.add_argument("--window", choices=["app", "browser"], default="browser",
                   help="여는 방식: app 은 Edge·Chrome 의 전용 창 (ASKDB_WINDOW 가 있으면 그 값)")
    p.add_argument("--control-stdio", action="store_true", help=argparse.SUPPRESS)  # the desktop app's child
    p = sub.add_parser("app", help="데스크톱 앱 창 실행 (pip install \"askdb[desktop]\")")
    p.add_argument("--login", action="store_true", help=argparse.SUPPRESS)  # started at sign-in
    actions = sub.add_parser("remote", help="이 서버의 askdb (데스크톱 앱이 ssh 로 씁니다)").add_subparsers(
        dest="action", required=True)
    p = actions.add_parser("attach", help="연결: 없으면 시작하고 앱과 이어 줍니다")
    p.add_argument("--protocol", type=int, default=1)
    p = actions.add_parser("serve", help=argparse.SUPPRESS)
    p.add_argument("--idle-exit", type=float, default=10.0, help="창도 작업도 없이 이 분이 지나면 끝냅니다")
    actions.add_parser("status", help="실행 중인지 보기")
    p = actions.add_parser("stop", help="끄기")
    p.add_argument("--force", action="store_true", help="작업 중이어도 끄기")
    p = actions.add_parser("ticket", help="앱 없이 브라우저로 열 주소 만들기")
    p.add_argument("--front", type=int, required=True, help="PC 에서 ssh -L 에 쓰는 포트")
    p = actions.add_parser("set-data", help="프로젝트 저장 위치 바꾸기 (askdb 를 끈 상태에서)")
    p.add_argument("folder", help="새 저장 위치")
    p = sub.add_parser("data", help="프로젝트 저장 위치 보기·바꾸기")
    actions = p.add_subparsers(dest="action", required=True)
    p = actions.add_parser("show", help="저장 위치와 정해진 방식 보기")
    p.add_argument("--json", action="store_true", help="JSON 으로 출력")
    p = actions.add_parser("set", help="옮기지 않고 저장 위치만 바꾸기 (askdb 를 끈 상태에서)")
    p.add_argument("folder", nargs="?", help="새 저장 위치 (전체 경로 또는 현재 폴더 기준)")
    p.add_argument("--default", action="store_true", help="기본 위치로 되돌리기")
    p.add_argument("--yes", action="store_true", help="경고를 확인했다고 보고 계속")
    p.add_argument("--backup-folder", metavar="폴더", help="백업을 둘 폴더 (askdb 가 켜져 있어도 됩니다)")
    p.add_argument("--backup-default", action="store_true", help="백업 폴더를 기본(저장 위치의 _backups)으로")
    p.add_argument("--keep", type=int, metavar="N", help="자동 백업을 최근 N개(1~30) 남기기")
    p = actions.add_parser("move", help="데이터를 새 위치로 옮기기: 복사, 대조, 전환 (askdb 를 끈 상태에서)")
    p.add_argument("folder", help="새 저장 위치 (전체 경로 또는 현재 폴더 기준)")
    p.add_argument("--skip-derived", action="store_true", help="받아 온 사본(저장소·웹사이트)과 분석 DB는 옮기지 않기")
    p.add_argument("--yes", action="store_true", help="경고를 확인했다고 보고 계속")
    p = actions.add_parser("recover", help="끝나지 않은 이동을 확인하고 되돌리기")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--rollback", action="store_true", help="복사하던 것을 지우고 원래대로")
    mode.add_argument("--revive", metavar="폴더", help="옮긴 위치를 잃었을 때 이전 폴더를 다시 저장 위치로")
    p = command("export", "프로젝트를 다른 PC로 옮기는 파일(zip)로 내보내기")
    p.add_argument("folder", help="zip 파일을 만들 폴더")
    p.add_argument("--no-chats", action="store_true", help="대화를 넣지 않기")
    p.add_argument("--no-uploads", action="store_true", help="올린 파일을 넣지 않기")
    p.add_argument("--no-wiki", action="store_true", help="위키를 넣지 않기")
    p.add_argument("--no-styles", action="store_true", help="사용자 문서 양식을 넣지 않기")
    p.add_argument("--no-dashboards", action="store_true", help="대시보드를 넣지 않기")
    p.add_argument("--reports", action="store_true", help="리포트 파일(artifacts)도 넣기")
    given = argparse.ArgumentParser(add_help=False)  # `import` takes its folder after `--name`: parsed apart, below
    given.add_argument("zip", help="askdb가 만든 zip 파일")
    given.add_argument("--name", required=True, help="새 프로젝트 이름 (띄어쓰기 가능, 폴더 이름은 여기서 만들어짐)")
    given.add_argument("workspace", nargs="?", default=None, help="프로젝트들의 상위 폴더 (없으면 설정한 위치, 그것도 없으면 기본 위치)")
    sub.add_parser("import", parents=[given], help="내보낸 파일(zip)이나 백업을 새 프로젝트로 가져오기")
    p = sub.add_parser("doctor", help="AI 연결 진단 결과 출력 (붙여 넣어 보낼 수 있음)")
    p.add_argument("--no-model", action="store_true", help="모델에 아무것도 보내지 않음")
    p.add_argument("--output", metavar="FILE", help="결과를 UTF-8 파일로 저장 (Windows PowerShell 에서 권장)")
    p = sub.add_parser("pst-check", help="Outlook 데이터 파일(.pst/.ost) 진단: 형식, 폴더별 메일 수, 읽기 시간 (메일 내용은 출력하지 않음)")
    p.add_argument("file", help=".pst 또는 .ost 파일")
    p.add_argument("--names", action="store_true", help="폴더 이름도 출력")
    p.add_argument("--limit", type=int, default=200_000, help="머리글을 읽을 최대 메일 수 (기본 200000)")
    p = sub.add_parser("account", help="설정 폴더(이 계정의 설정) 보기, 설정 백업·복원, 이전 위치 가져오기")
    actions = p.add_subparsers(dest="action", required=True)
    p = actions.add_parser("show", help="설정 폴더, 파일마다 담긴 것, 쓸 수 있는지")
    p.add_argument("--json", action="store_true", help="JSON 으로 출력")
    p = actions.add_parser("backup", help="설정 백업 만들기 (API 키는 넣지 않음)")
    p.add_argument("--folder", help="만들 폴더 (기본: 백업 폴더)")
    p.add_argument("--with-vault", action="store_true", help="비밀 저장소(API 키)를 암호로 잠가 넣기")
    p = actions.add_parser("restore", help="설정 백업 복원 (바뀌는 것을 먼저 보여 줌)")
    p.add_argument("file", help="askdb-settings-….zip")
    p.add_argument("--apply-location", action="store_true", help="백업의 저장 위치 설정도 적용")
    p.add_argument("--with-vault", action="store_true", help="비밀 저장소도 복원 (암호를 물음)")
    p.add_argument("--yes", action="store_true", help="묻지 않고 복원")
    p = actions.add_parser("legacy", help="이전 버전이 다른 곳에 남긴 설정·프로젝트 찾기와 복사")
    p.add_argument("--import-projects", metavar="폴더", help="그 폴더의 프로젝트를 복사 (같은 이름은 건너뜀)")
    p.add_argument("--import-settings", metavar="폴더", help="그 폴더의 설정 파일을 복사 (있는 것은 그대로)")
    p.add_argument("--replace", action="store_true", help="--import-settings: 여기 것이 더 오래됐으면 바꾸기 (사본을 남김)")
    p.add_argument("--dismiss", metavar="폴더", help="그 위치를 다시 묻지 않기")
    hub_cli.add_parser(sub)
    p = sub.add_parser("settings", help="AI 연결 설정 보기·바꾸기")
    p.add_argument("--backend", choices=[*backends.BACKENDS, "none"])
    p.add_argument("--model", help='모델 ID ("" 이면 기본 모델)')
    from . import vectors_cli

    vectors_cli.add_parser(sub)
    words = sys.argv[1:] if argv is None else argv
    if words[:1] == ["import"]:  # argparse would not let the folder follow the option of a sub-command
        args = argparse.ArgumentParser(prog="askdb import", parents=[given]).parse_intermixed_args(words[1:])
        args.command = "import"
    else:
        args = parser.parse_args(argv)
    if args.command == "doctor":
        text, ok = backends.doctor(not args.no_model)
        if args.output:
            try:
                Path(args.output).write_text(text, encoding="utf-8", newline="\n")
            except OSError as exc:
                sys.exit(f"진단 결과를 저장하지 못했습니다: {args.output} ({exc.strerror})")
            print(f"진단 결과를 저장했습니다: {args.output}")
        else:
            print(text, end="")
        sys.exit(0 if ok else 1)
    if args.command == "pst-check":
        from . import mailbox

        sys.exit(mailbox.diagnose(Path(args.file).expanduser(), args.names, max(1, args.limit)))
    if args.command == "settings":
        settings_command(args.backend, args.model)
        return
    if args.command == "hub":
        hub_cli.command(args)
        return
    if args.command == "connections":
        print(connections.describe(backends.load_settings()[0]))
        return
    if args.command == "data":
        data_command(args)
        return
    if args.command == "account":
        if args.action == "show":
            account_show(args.json)
        elif args.action == "backup":
            account_backup(args.folder, args.with_vault)
        elif args.action == "restore":
            account_restore(args.file, args.apply_location, args.with_vault, args.yes)
        else:
            account_legacy(args)
        return
    if args.command == "embed":
        sys.exit(vectors_cli.command(args))
    if args.command == "remote":
        if args.action == "set-data":  # the same setting the screen's 저장 위치 writes
            data_set(args.folder, False, False, None, False, None)
            return
        from . import remote

        sys.exit(remote.command(args))
    if args.command == "import":
        import_command(args)
        return
    if args.command == "web":
        from .web import serve

        workspace = None if args.workspace is None else Path(args.workspace)
        if args.control_stdio:
            from .control import Stdio

            serve(workspace, args.port, False, control=Stdio())
            return
        serve(workspace, args.port, not args.no_open, args.window)
        return
    if args.command == "app":
        from .shell import main as shell_main

        shell_main(login=args.login)
        return
    project = Project(args.project)
    moved = location.tombstone(project.root.parent)
    if moved is not None:  # the workspace of this project was moved: it is not served any more (design §4.8)
        sys.exit(f"이 폴더는 {moved.get('to', '')} 로 옮겨졌습니다. 새 위치의 프로젝트를 지정하세요.")

    if args.command == "init":
        project.init()
        print(f"프로젝트를 만들었습니다: {project.root}")
    elif args.command == "export":
        export_command(project, args)
    elif args.command == "wiki":
        wiki_command(project, args)
    elif args.command == "add":
        render = None
        if args.render:
            from . import webrender

            print(f"브라우저로 그려 읽기: {webrender.CONSENT}\n브라우저: {webrender.describe()}")
            render = {"mode": args.render, "hosts": args.render_host}
        elif args.render_host:
            sys.exit("--render-host 는 --render 와 함께 씁니다")
        entry = sources.add(project, args.target, args.name, args.exclude, args.include,
                            verify=not args.no_verify, max_pages=args.max_pages, analytics=not args.no_analytics,
                            render=render)
        if isinstance(entry.get("analytics"), dict):
            print("모든 브랜치와 전체 이력을 받습니다. 새 브랜치와 삭제된 브랜치는 갱신할 때 반영됩니다. "
                  "(기본 브랜치만: --no-analytics)")
        if entry.get("network") == "private":
            print("내부망 주소로 확인했습니다. 이 호스트 밖으로는 나가지 않습니다.")
        print(f"추가: {entry}\n이제 `askdb sync {args.project}` 를 실행하세요.")
    elif args.command == "sync":
        from . import repo_sync
        from .model import sync

        def emit(event: dict) -> None:
            print(json.dumps(event, ensure_ascii=False), flush=True)

        if getattr(args, "swap_gate", False):
            from . import model as model_module

            def gate() -> None:
                emit({"stage": "swap_wait"})
                sys.stdin.readline()  # "go", or nothing when the server is gone: nobody reads the old file then

            model_module.SWAP_GATE = gate
        if args.publish and args.quick:
            sys.exit("--publish 는 --quick 과 함께 쓸 수 없습니다. 저장소 자료만 반영하거나, 빠른 동기화만 하세요.")
        if args.only or args.only_changed:
            from . import ingest

            ingest.SCOPE = {"only": set(args.only) or None, "changed": args.only_changed}
        from . import outlook_close

        outlook_close.MODE = args.outlook_close if not (args.quick or args.publish) else None
        try:
            with stoppable():
                stats = sync(project, pull=not (args.no_pull or args.quick), strict=args.strict,
                             progress=emit if args.progress else None, keep_if_source_fails=args.keep_if_source_fails,
                             **({"only": args.source} if args.source is not None else {}),
                             **({"quick": True} if args.quick else {}), **({"publish": True} if args.publish else {}), **({"full": True} if args.full else {}))
        except repo_sync.Stopped:
            sys.exit(repo_sync.STOPPED)
        finally:
            mode, outlook_close.MODE = outlook_close.MODE, None
            if mode and osdep.WINDOWS and outlook_close.marker().is_file():
                with contextlib.suppress(OSError):
                    outcome = outlook_close.finish(outlook_close.WinLayer())
                    if outcome.notes:
                        print(" ".join(outcome.notes), file=sys.stderr)
        if args.progress:
            emit({"stage": "done", "stats": stats})
        else:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
            if stats.get("mailbox_failures"):
                from . import statlog

                sys.exit(statlog.sync_problem(stats))
    elif args.command == "repo":
        repo_command(project, args)
    elif args.command == "mcp":
        from .mcp_server import run as mcp_run

        mcp_run(project, args)
    elif args.command == "research":  # 딥리서치 (research_cli)
        from . import research_cli

        sys.exit(research_cli.run(project, args))
    elif args.command == "eval":
        ok = evals.print_gold(project) if args.gold_only else evals.run(project, args.repeat)
        sys.exit(0 if ok else 1)
    else:
        try:
            if args.command == "review":
                review(project)
            elif args.command == "sql":
                print(json.dumps(run_query(project.warehouse, args.query), ensure_ascii=False, indent=2))
            else:
                from .agent import analyst, render_text

                if not project.warehouse.exists():
                    raise QueryError("먼저 `askdb sync` 를 실행하세요.")
                from . import wiki

                wiki.catch_up_quietly(project, {})  # pages edited by hand
                from . import apps

                questions = [args.question] if args.command == "ask" else prompt_lines()
                request = request_of(args)
                # An app connection answers here only when the person switched "terminal" on (app_usage).
                with apps.purpose("terminal"):
                    asyncio.run(analyst(project, questions,
                                        lambda _, a: print(render_text(a)), verbose=True, request=request))
        except QueryError as exc:
            sys.exit(str(exc))
