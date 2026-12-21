"""Optional, user-approved graceful shutdown for locked local PSTs only.

One lock and one recovery marker per Windows account, independent of the project.
No attachment, ordinary folder, OST or live-Outlook source can request a shutdown.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import osdep, outlook_live, pst_open, sync_plan
from .outlook_windows import WinLayer

MODE = None  # set only by the sync subcommand
REOPEN = ("minimized", "previous", "tray")
DEFAULTS = {"allow": False, "idle_minutes": 10, "window": None, "reopen": "minimized"}
UNKNOWN = "Outlook 상태를 확인할 수 없어 닫지 않았습니다."
FAILED = "Outlook을 다시 열지 못했습니다. 직접 열어 주세요."
BLOCKERS = {"inspectors": "Outlook에서 작성 중인 창이 있어 건너뜀", "outbox": "보낼 편지함에 메일이 남아 있어 미룸",
            "no_com": UNKNOWN, "image": "Outlook 실행 파일 경로를 확인하지 못해 닫지 않았습니다."}


def checked(value) -> dict:
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError("메일 설정을 확인하세요.")
    result = {**DEFAULTS, **value}
    if type(result["allow"]) is not bool or result["reopen"] not in REOPEN:
        raise ValueError("Outlook 자동 종료 허용과 다시 열기 설정을 확인하세요.")
    minutes = result["idle_minutes"]
    if type(minutes) is not int or not 1 <= minutes <= 240:
        raise ValueError("컴퓨터를 쓰지 않은 시간은 1~240분으로 정하세요.")
    if not sync_plan.window_ok(result["window"]):
        raise ValueError("허용 시간대는 시작과 끝이 다른 시각으로 정하세요.")
    return result


def settings() -> dict:
    from . import backends

    data, error = backends.load_settings()
    return checked(data.get("outlook_close", {})) if not error else dict(DEFAULTS)


def marker() -> Path:
    from . import backends

    return backends.settings_path().with_name("outlook-closed-by-askdb.json")


def write(path, value):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    temp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle)
            handle.flush()
            os.fsync(handle.fileno())
        osdep.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextlib.contextmanager
def _lock():
    path = marker().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        acquired = osdep.try_lock(handle)
        try:
            yield acquired
        finally:
            if acquired:
                osdep.unlock(handle)


def target(source) -> Path | None:
    name = source.get("file")
    if not isinstance(name, str) or not name.lower().endswith(".pst") or Path(name).name != name:
        return None
    if source.get("type") != "folder" or not isinstance(source.get("path"), str):
        return None
    path = Path(source["path"]) / name
    if not path.is_absolute() or str(path).startswith(("//", "\\\\")):
        return None
    return path


def consented(source, mode):
    option = source.get("outlook_close")
    if not isinstance(option, dict) or option.get("on") is not True:
        return False
    try:
        dt.datetime.fromisoformat(option.get("consent_at"))
    except (TypeError, ValueError):
        return False
    return mode == "manual" or (mode == "auto" and option.get("always") is True)


def grant(project, source, on=None):
    """A copied project.yaml cannot opt a different computer into a desktop action."""
    identity = json.dumps([str(project.root), source["name"], str(target(source))])
    key = hashlib.sha256(identity.encode()).hexdigest()
    path = marker().with_name("outlook-consent") / (key + ".json")
    option = source.get("outlook_close") or {}
    if on is True:
        write(path, option)
    elif on is False:
        path.unlink(missing_ok=True)
    try:
        return bool(option) and not path.is_symlink() and json.loads(path.read_text(encoding="utf-8")) == option
    except (OSError, ValueError):
        return False


def approved(project, entries, mode):
    return [s for s in entries if consented(s, mode) and target(s) and grant(project, s)]


def locked_sources(win, sources, mode):
    found = []
    for source in sources:
        path = target(source)
        if not path or not consented(source, mode):
            continue
        try:
            if osdep.WINDOWS and osdep.volume_kind(path) == "remote":
                continue
            if path.is_file() and not osdep.is_link(path) and not win.can_open(path):
                found.append(source)
        except (pst_open.Blocked, OSError):
            continue  # Denied is never a reason to close the application
    return found


def blockers(state):
    if not isinstance(state, dict) or any(type(state.get(k)) is not int or state[k] < 0 for k in ("inspectors", "outbox")):
        return ["no_com"]
    return [key for key in ("inspectors", "outbox") if state[key]]


def _verified(win, image):
    exe = win.registry_exe()
    return bool(exe and image and Path(exe).is_absolute() and Path(exe).name.lower() == "outlook.exe"
                and not str(exe).startswith(("//", "\\\\")) and Path(exe).is_file()
                and os.path.normcase(str(exe)) == os.path.normcase(str(image)))


def _args(argv):
    args = []
    words = list(argv or [])
    for i, s in enumerate(words):
        if not isinstance(s, str):
            continue
        if s.lower() == "/profile" and "/profile" not in args and i + 1 < len(words):
            profile = words[i + 1]
            if (isinstance(profile, str) and 0 < len(profile) <= 255 and profile.strip() == profile
                    and not profile.startswith(("/", "-")) and not any(c in profile for c in '"\r\n\x00/\\')):
                args += ["/profile", profile]
        if s.lower() == "/recycle" and "/recycle" not in args:
            args.append("/recycle")
    return args


@dataclass
class Outcome:
    notes: list[str] = field(default_factory=list)
    reopened: bool = False

    def skip(self, note):
        self.notes.append(note)
        return self


def _wait(win, seconds, test):
    until = win.monotonic() + seconds
    while True:
        if result := test():
            return result
        if win.monotonic() >= until:
            return None
        win.sleep(0.25)


def _restart(win, record, result, focus=0, minimal=False):
    if record.get("restart_tried") is not False:
        return
    try:
        if win.outlook_pids():
            marker().unlink(missing_ok=True)  # the person already started it
            return
        if not _verified(win, record["exe"]):
            result.skip(FAILED)
            return
        record["restart_tried"] = True
        write(marker(), record)
    except OSError:
        result.skip(FAILED)
        return
    try:
        pid = win.start(record["exe"], _args(record["args"]))
        if not pid:
            result.skip(FAILED)
            return
        result.reopened = True

        def main():
            hwnd = win.main_window(pid)
            return hwnd if hwnd and win.window_pid(hwnd) == pid and win.window_class(hwnd) == "rctrl_renwnd32" else None

        hwnd = _wait(win, 30, main)
        if hwnd:
            prior = record.get("window") if not minimal and record.get("reopen") == "previous" else None
            how = {"normal": "normal", "maximized": "minimized_max"}.get(prior, "minimized")
            win.show(hwnd, how)
        else:
            result.skip("Outlook을 다시 열었지만 창을 확인하지 못했습니다.")
        if (focus and win.window_pid(win.foreground()) == pid
                and win.window_pid(focus) not in (0, pid, record["pid"])):
            win.set_foreground(focus)
    except OSError:
        result.skip(FAILED)
    finally:
        marker().unlink(missing_ok=True)


def _pending(win, startup):
    result = Outcome()
    if not marker().is_file() or marker().is_symlink():
        return result
    with _lock() as held:
        if not held:
            return result
        try:
            record = json.loads(marker().read_text(encoding="utf-8"))
            if not isinstance(record, dict) or type(record.get("sync_pid")) is not int:
                raise ValueError
            if startup and win.alive(record["sync_pid"]):
                return result  # another process is still reading
            if not startup and record["sync_pid"] != os.getpid():
                return result
            age = dt.datetime.now().astimezone() - dt.datetime.fromisoformat(record["closed_at"])
            if (record.get("version") == 1 and record.get("state") in ("asked", "closed")
                    and type(record["pid"]) is int and 0 <= age.total_seconds() < 86400 and not win.outlook_pids()
                    and record["restart_tried"] is False and isinstance(record["args"], list)):
                _restart(win, record, result, minimal=startup)
            # A still-open, unresponsive Outlook may exit later. Leave that marker for next startup.
            if startup or result.reopened or record.get("state") != "asked":
                marker().unlink(missing_ok=True)
        except (ValueError, KeyError, TypeError, OverflowError):
            marker().unlink(missing_ok=True)
    return result


def recover(win):
    return _pending(win, True)


def finish(win):
    return _pending(win, False)


def run(win, sources, mode, settings, report=None, *, read=None, project="", now=None):
    result = Outcome()
    config = checked(settings)
    if not config["allow"] or mode not in ("auto", "manual"):
        return result
    needed = locked_sources(win, sources, mode)
    if not needed:
        return result
    if mode == "auto":
        if not sync_plan.inside(config["window"], now or dt.datetime.now()):
            return result.skip("Outlook 자동 종료 허용 시간대가 아니라 미뤘습니다.")
        if win.idle_seconds() < config["idle_minutes"] * 60:
            return result.skip("컴퓨터를 사용 중이라 Outlook을 닫지 않았습니다.")

    def progress(name):
        if report:
            report({"stage": "item", "name": "메일: " + name})

    with _lock() as held:
        if not held or marker().exists():
            return result.skip("다른 동기화에서 Outlook을 사용했거나 복구를 기다리고 있습니다.")
        pids = win.outlook_pids()
        if not pids:
            return result
        if len(pids) != 1:
            return result.skip(UNKNOWN)
        pid = pids[0]
        state = win.com_state()
        if blocked := blockers(state):
            return result.skip(BLOCKERS[blocked[0]])
        if "stores" in state:
            stores = {os.path.normcase(str(s)) for s in state["stores"]}
            needed = [s for s in needed if os.path.normcase(str(target(s))) in stores]
            if not needed:
                return result.skip("Outlook에서 이 PST 파일을 사용하지 않아 닫지 않았습니다.")
        exe = win.image_path(pid)
        if not _verified(win, exe):
            return result.skip(BLOCKERS["image"])
        focus, hwnd = win.foreground(), win.main_window(pid)
        if focus and win.window_pid(focus) == pid:
            focus = 0
        option = needed[0]["outlook_close"].get("reopen") or config["reopen"]
        record = {"version": 1, "state": "asked", "closed_at": dt.datetime.now().astimezone().isoformat(),
                  "pid": pid, "sync_pid": os.getpid(), "project": str(project), "exe": str(exe),
                  "args": _args(win.command_line(pid)), "window": win.window_state(hwnd) if hwnd else "hidden",
                  "reopen": option, "restart_tried": False}
        if mode == "auto" and not sync_plan.inside(config["window"], now or dt.datetime.now()):
            return result.skip("Outlook 자동 종료 허용 시간대가 아니라 미뤘습니다.")
        if mode == "auto" and win.idle_seconds() < config["idle_minutes"] * 60:
            return result.skip("컴퓨터를 사용 중이라 Outlook을 닫지 않았습니다.")
        progress("Outlook을 잠깐 닫는 중")
        write(marker(), record)
        try:
            if not win.com_quit():
                if (win.alive(pid) and (not hwnd or win.window_pid(hwnd) != pid
                        or win.window_class(hwnd) != "rctrl_renwnd32" or blockers(win.com_state())
                        or not win.post_close(hwnd))):
                    marker().unlink(missing_ok=True)
                    return result.skip(UNKNOWN)
            if not _wait(win, 60, lambda: not win.alive(pid)):
                return result.skip("Outlook이 닫히지 않아 건너뜀: 저장하지 않은 항목이 있을 수 있습니다.")
            record["state"] = "closed"
            write(marker(), record)
            if not _wait(win, 10, lambda: all(win.can_open(target(s)) for s in needed)):
                return result.skip("PST 파일 잠금이 풀리지 않아 건너뛰었습니다.")
            progress("읽는 중")
            if read:
                for source in needed:
                    read(source)
            result.notes.append(f"Outlook을 잠깐 닫고 읽었습니다 (PST {len(needed)}개)")
            win.sleep(2)
        finally:
            if not win.alive(pid):
                with contextlib.suppress(Exception):
                    progress("Outlook을 다시 여는 중")
                _restart(win, record, result, focus)
    return result


def probe(project, selected=None):
    config = settings()
    answer = {"available": outlook_live.on_windows() and config["allow"], "needed": [],
              "outlook": "none", "blockers": [], "always": False}
    if not answer["available"]:
        return answer
    entries = approved(project, project.load()["sources"], "manual")
    if selected is not None:
        entries = [s for s in entries if s["name"] in selected]
    if not entries:
        return answer
    try:
        win = WinLayer()
        needed = locked_sources(win, entries, "manual")
        pids = win.outlook_pids() if needed else []
        if not pids:
            return answer
        answer.update(outlook="running", needed=[{"source": s["name"], "file": s["file"]} for s in needed],
                      always=all(s["outlook_close"].get("always") is True for s in needed))
        answer["blockers"] = (blockers(win.com_state()) if len(pids) == 1 and _verified(win, win.image_path(pids[0]))
                              else ["image"])
    except OSError:
        answer["blockers"] = ["no_com"]
    return answer


def batch(loader, project, configured, mode, report=None):
    from . import mailbox

    if mode not in ("auto", "manual") or not outlook_live.on_windows():
        return
    config = settings()
    if not config["allow"]:
        return
    entries = approved(project, [s for s in configured if s["name"] not in loader.frozen], mode)
    if not entries:
        return

    def read(source):
        name, rel = source["name"], source["file"]
        loader.preread[name, rel] = mailbox.sync(loader.mailbox_dir, name, rel, target(source),
            source.get("outlook_items") or mailbox.DEFAULT_KINDS, report,
            scope=source.get("mail_scope"), copy=source.get("mail_copy") is True)

    try:
        result = run(WinLayer(), entries, mode, config, report, project=project.root, read=read)
        loader.outlook_notes.extend(result.notes)
    except (OSError, pst_open.Blocked):
        loader.outlook_notes.append(UNKNOWN)


def recover_local():
    """A failed desktop check must never prevent the application from starting."""
    if outlook_live.on_windows() and marker().is_file():
        with contextlib.suppress(OSError):
            return recover(WinLayer())
    return Outcome()
