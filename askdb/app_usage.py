"""Wider use of an app connection (the person's own signed-in CLI): the switches, their consent, the
budget caps, the usage counter, the back-off after a plan or rate limit, and one run at a time per
account across every askdb process of this PC.

A person's click (a chat question, "AI에게 시키기", one evaluation case, the connection test) needs none
of the switches. Work that asks many times or that no one watches (wiki auto-build, an evaluation of
several cases, `askdb ask` in a terminal) runs only when its switch is on, its consent is of the current
text, the caps leave room and no limit was reported recently. Every run, whatever it is for, waits for
the one before it: in this process by an asyncio lock (backends.app_lock), across processes by a lock
file that the operating system releases when a process ends.

Two files beside settings.json: `app-wider.json` (switches, consent, caps) and `app-usage.json` (when
each run started and for what, the back-off). Neither holds anything of the account.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import time
from pathlib import Path

from . import osdep

FEATURES = {
    "wiki_build": ("위키 자동 만들기", "문서를 읽어 위키 쪽을 만드는 일괄 작업입니다. 문서 조각마다 한 번씩, 여러 번 요청합니다."),
    "evals": ("여러 문항 평가", "평가 문항 여러 개를 차례로 묻습니다. 문항마다 한 번 이상 요청합니다."),
    "sched": ("예약 작업", "에이전트의 예약 작업이 정한 시각에 요청을 보냅니다. 작업마다 여러 번 요청할 수 있습니다."),
    "terminal": ("터미널 askdb ask", "터미널의 askdb ask 와 질문 입력 모드에서 이 연결을 씁니다. 화면에서 누르지 않은 실행입니다."),
}
TEXT_VERSION = 1  # of CONSENT below; raising it switches every wider use off until agreed again
CONSENT = ("이 기능을 켜면 askdb가 사람이 화면에서 누르지 않아도 본인 계정으로 요청을 보냅니다. 요청마다 본인 요금제의 사용 "
           "한도가 차감되고, 서비스 약관과 규정이 그대로 적용됩니다. 아래 한도를 넘거나 앱이 사용 한도·요청 제한을 알리면 "
           "askdb는 즉시 멈추고 다시 시도하지 않습니다. 요청은 한 번에 하나씩만 보냅니다.")
DEFAULT_CAPS = {"hour": 20, "day": 100}
MAX_CAP = 1000
KEEP = 4000  # runs remembered (a day's worth at most)
DAY, HOUR = 86_400, 3_600
LIMIT_WAIT, LIMIT_MAX = 30 * 60, 6 * HOUR  # seconds after a plan or rate limit, doubling, at most
BUSY_WAIT, BUSY_MAX = 2 * 60, 30 * 60  # after "overloaded"
PURPOSES = {"click": "화면에서 누른 작업", "test": "연결 테스트", **{k: v[0] for k, v in FEATURES.items()}}

OFF = "{label}에 앱 연결을 쓰려면 설정 › AI 연결 › '더 넓게 쓰기'에서 켜고 동의하세요."
OLD_CONSENT = "{label}의 동의 내용이 바뀌었습니다. 설정 › AI 연결 › '더 넓게 쓰기'에서 다시 동의하세요."
OVER_HOUR = "앱 연결의 시간당 한도({cap}회)에 도달해 {label}을(를) 멈췄습니다. {at} 이후에 다시 하거나 설정에서 한도를 바꾸세요."
OVER_DAY = "앱 연결의 하루 한도({cap}회)에 도달해 {label}을(를) 멈췄습니다. {at} 이후에 다시 하거나 설정에서 한도를 바꾸세요."
BACKED_OFF = ("앱이 {why}을(를) 알려 {at}까지 {label}을(를) 멈췄습니다. 다시 시도하지 않습니다. "
              "급하면 화면에서 직접 질문해 보세요.")
WHY = {"limit": "사용 한도 도달 또는 요청 제한", "busy": "서비스 혼잡"}

_waiting: dict[str, int] = {}  # app -> runs of this process waiting for their turn
_running: dict[str, str] = {}  # app -> what the run of this process that has the turn is for


def queued(app: str, waiting: bool, done: bool = False) -> None:
    """Counts a run of this process that waits for another one of this process."""
    if waiting:
        _waiting[app] = max(0, _waiting.get(app, 0) + (-1 if done else 1))


def folder() -> Path:
    from . import account

    return account.folder()


def _read(name: str) -> dict:
    try:
        data = json.loads((folder() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(name: str, data: dict) -> None:
    path = folder() / name
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    osdep.replace(temp, path)


def _at(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%m-%d %H:%M")


# --- switches, consent and caps ---------------------------------------------------------------------

def _int(value, default: int) -> int:
    return value if type(value) is int and 1 <= value <= MAX_CAP else default


def wider(app: str) -> dict:
    """{"features": {feature: {"on", "at", "version"}}, "caps": {"hour", "day"}}; damaged parts are their
    defaults (off)."""
    section = _read("app-wider.json").get(app)
    section = section if isinstance(section, dict) else {}
    features = section.get("features") if isinstance(section.get("features"), dict) else {}
    caps = section.get("caps") if isinstance(section.get("caps"), dict) else {}
    out = {"features": {}, "caps": {key: _int(caps.get(key), value) for key, value in DEFAULT_CAPS.items()}}
    for feature in FEATURES:
        given = features.get(feature) if isinstance(features.get(feature), dict) else {}
        out["features"][feature] = {"on": given.get("on") is True, "at": given.get("at") if isinstance(given.get("at"), str) else None,
                                    "version": given.get("version") if type(given.get("version")) is int else None}
    return out


def _save(app: str, section: dict) -> None:
    data = _read("app-wider.json")
    data[app] = section
    _write("app-wider.json", data)


def set_feature(app: str, feature: str, on: bool, agreed: bool = False) -> dict:
    """Switch one wider use. On needs `agreed` (the person ticked the consent of TEXT_VERSION)."""
    if feature not in FEATURES:
        raise ValueError("없는 기능입니다.")
    if type(on) is not bool:
        raise ValueError("켜짐/꺼짐(true/false)이어야 합니다.")
    if on and agreed is not True:
        raise ValueError("내용을 확인하고 동의해야 켤 수 있습니다.")
    section = wider(app)
    section["features"][feature] = ({"on": True, "at": dt.datetime.now().isoformat(timespec="seconds"),
                                     "version": TEXT_VERSION} if on else {"on": False, "at": None, "version": None})
    _save(app, section)
    return section


def set_caps(app: str, hour, day) -> dict:
    if not all(type(v) is int and 1 <= v <= MAX_CAP for v in (hour, day)):
        raise ValueError(f"한도는 1~{MAX_CAP} 사이의 정수입니다.")
    if hour > day:
        raise ValueError("시간당 한도는 하루 한도보다 클 수 없습니다.")
    section = wider(app)
    section["caps"] = {"hour": hour, "day": day}
    _save(app, section)
    return section


def drop(app: str) -> None:
    """Everything off: the app's own consent was withdrawn."""
    data = _read("app-wider.json")
    if data.pop(app, None) is not None:
        _write("app-wider.json", data)


def consent_text() -> dict:
    return {"text": CONSENT, "version": TEXT_VERSION,
            "features": [{"id": key, "label": label, "help": help_} for key, (label, help_) in FEATURES.items()]}


# --- usage, back-off and the decision -------------------------------------------------------------

def _usage(app: str) -> dict:
    section = _read("app-usage.json").get(app)
    section = section if isinstance(section, dict) else {}
    runs = [r for r in section.get("runs", []) if isinstance(r, list) and len(r) == 2
            and isinstance(r[0], (int, float)) and r[1] in PURPOSES] if isinstance(section.get("runs"), list) else []
    back = section.get("backoff") if isinstance(section.get("backoff"), dict) else None
    if back and not (isinstance(back.get("until"), (int, float)) and back.get("why") in WHY
                     and type(back.get("streak")) is int):
        back = None
    return {"runs": runs, "backoff": back}


def _save_usage(app: str, section: dict) -> None:
    data = _read("app-usage.json")
    data[app] = section
    _write("app-usage.json", data)


def counts(app: str, now: float | None = None) -> dict:
    """What the settings screen shows: runs in the last hour and day (all, and those of wider uses),
    by purpose today, the back-off, and this process's turn and queue."""
    now = time.time() if now is None else now
    section = _usage(app)
    day = [r for r in section["runs"] if now - r[0] < DAY]
    hour = [r for r in day if now - r[0] < HOUR]
    wide = [r for r in day if r[1] in FEATURES]
    back = section["backoff"] if section["backoff"] and section["backoff"]["until"] > now else None
    return {"hour": len(hour), "day": len(day), "wider_hour": len([r for r in wide if now - r[0] < HOUR]),
            "wider_day": len(wide), "by": {PURPOSES[p]: sum(1 for r in day if r[1] == p) for p in PURPOSES
                                           if any(r[1] == p for r in day)},
            "backoff": back and {"until": _at(back["until"]), "why": WHY[back["why"]]},
            "running": PURPOSES.get(_running.get(app, ""), None), "waiting": _waiting.get(app, 0)}


def refusal(app: str, purpose: str | None, now: float | None = None) -> str | None:
    """Why a run for `purpose` may not start now; None when it may. A click and the test always may."""
    if purpose in ("click", "test"):
        return None
    if purpose not in FEATURES:
        from . import apps

        return apps.UNATTENDED
    label = FEATURES[purpose][0]
    switch = wider(app)
    state = switch["features"][purpose]
    if not state["on"]:
        return OFF.format(label=label)
    if state["version"] != TEXT_VERSION:
        return OLD_CONSENT.format(label=label)
    now = time.time() if now is None else now
    section = _usage(app)
    back = section["backoff"]
    if back and back["until"] > now:
        return BACKED_OFF.format(why=WHY[back["why"]], at=_at(back["until"]), label=label)
    wide = sorted(r[0] for r in section["runs"] if r[1] in FEATURES and now - r[0] < DAY)
    hour = [t for t in wide if now - t < HOUR]
    caps = switch["caps"]
    if len(hour) >= caps["hour"]:
        return OVER_HOUR.format(cap=caps["hour"], label=label, at=_at(hour[0] + HOUR))
    if len(wide) >= caps["day"]:
        return OVER_DAY.format(cap=caps["day"], label=label, at=_at(wide[0] + DAY))
    return None


def record(app: str, purpose: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    section = _usage(app)
    section["runs"] = [r for r in section["runs"] if now - r[0] < DAY][-KEEP + 1:] + [[now, purpose]]
    _save_usage(app, section)


def finished(app: str, kind: str | None, reset: float | None = None, now: float | None = None) -> None:
    """After a run: `kind` "limit" or "busy" when the app said so (adapter.limit_of), else None, which
    ends a back-off."""
    now = time.time() if now is None else now
    section = _usage(app)
    old = section["backoff"]
    if kind is None:
        if old is None:
            return
        section["backoff"] = None
    else:
        streak = old["streak"] + 1 if old and old["why"] == kind else 0
        first, most = (LIMIT_WAIT, LIMIT_MAX) if kind == "limit" else (BUSY_WAIT, BUSY_MAX)
        wait = min(first * 2 ** min(streak, 10), most)
        until = reset if reset and now < reset < now + 7 * DAY else now + wait
        section["backoff"] = {"until": until, "why": kind, "streak": streak}
    _save_usage(app, section)


def clear_backoff(app: str) -> None:
    finished(app, None)


# --- one run at a time per account, across processes --------------------------------------------------

def _try_lock(handle) -> bool:
    return osdep.try_lock(handle)


def _unlock(handle) -> None:
    osdep.unlock(handle)


class Refused(RuntimeError):
    """A run that may not start (its message is for the person)."""


_turns: dict[str, int] = {}  # app -> runs of this process that hold a turn now


def _lock_path(app: str, number: int) -> Path:
    return folder() / (f"app-{app}.lock" if number == 0 else f"app-{app}.lock.{number}")


@contextlib.asynccontextmanager
async def turn(app: str, purpose: str, on_wait=None, poll: float = 0.25, parallel: int = 1):
    """Wait for the account's turn (another askdb process may hold it), then check the switches, caps
    and back-off once more and count the run. `on_wait()` is called once if it has to wait.
    `parallel` (default 1: one run at a time) lets up to that many runs of the account go at once, in this
    process and in every other askdb of this PC: each of them holds one of the files app-{app}.lock,
    app-{app}.lock.1, ... ."""
    parallel = max(1, int(parallel))
    path = _lock_path(app, 0)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = None
    told = False
    _waiting[app] = _waiting.get(app, 0) + 1
    try:
        while handle is None:
            for number in range(parallel):
                trying = open(_lock_path(app, number), "a+b")
                if _try_lock(trying):
                    handle = trying
                    break
                trying.close()
            if handle is None:
                if not told and on_wait:
                    on_wait()
                told = True
                await asyncio.sleep(poll)
    except BaseException:
        if handle is not None:
            handle.close()
        raise
    finally:
        _waiting[app] -= 1
    _turns[app] = _turns.get(app, 0) + 1
    try:
        if reason := refusal(app, purpose):
            raise Refused(reason)
        try:
            record(app, purpose)
        except OSError as exc:  # a budget that cannot be counted does not let work no one watches go on
            if purpose in FEATURES:
                raise Refused(f"사용 횟수를 기록하지 못해 멈췄습니다 ({exc.strerror}). 설정 폴더를 확인하세요.") from None
        _running[app] = purpose
        yield
    finally:
        _turns[app] -= 1
        if _turns[app] <= 0:
            _turns.pop(app, None)
            _running.pop(app, None)
        _unlock(handle)
        handle.close()
