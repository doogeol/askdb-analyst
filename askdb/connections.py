"""Several AI connections at once: the registry (docs/design-multi-ai.md, docs/connections-contract.md).

A connection is a destination: the program never changes it on its own. `resolve` names the connection a piece of
work uses, `status` says whether it can be used; an unavailable one is refused with an object that lists the others
and is never replaced. `backends` is imported inside functions (it imports this module)."""
import dataclasses
import datetime as dt
import json
import os
import re
import statistics
import threading
from pathlib import Path

import yaml

from . import apps, direct

STATES = ("ready", "untested", "login", "consent", "blocked", "missing", "off")
CHIPS = {"ready": "사용 가능", "untested": "테스트 필요", "login": "로그인 필요", "consent": "전송 동의 필요",
         "blocked": "이 프로젝트에서 사용 안 함", "missing": "설치 안 됨 · 지원 안 함", "off": "꺼짐"}
SLOW_CHIP = "오래 걸림"
SLOW_SECONDS, SLOW_SAMPLES = 120, 5
LIMIT_DEFAULT, LIMIT_MOST = None, 20  # None: as many as the global number allows
APP_LIMIT = 1  # an app's consent text promises one request at a time; the person may raise it
MAX_ASKS, MOST_ASKS = 20, 20  # model runs at the same time over every connection: default and most
CONSENT_TEXT = 1  # the version of the claude_api transfer text
FEATURES = ("wiki_ai", "wiki_build", "evals", "reports", "chat", "image", "summary", "sched")
# 설정 › AI 연결 › 용도별 연결: the screen's names of the purposes and the feature each one sets
PURPOSES = {"chat": "chat", "wiki": "wiki_ai", "image": "image", "summary": "summary", "judge": "judge"}
PURPOSE_LABELS = {"chat": "대화", "wiki": "위키", "image": "그림 읽기", "summary": "요약", "judge": "판정"}
LEVEL_CHIPS = {"ok": "사용 가능", "check": "확인 필요", "error": "오류", "off": "꺼짐"}
UNATTENDED = ("wiki_build", "evals")  # work nobody clicks for: never an app connection (apps.UNATTENDED)
LEVELS = ("request", "chat", "feature", "project", "user")
CHOICES = ["test", "settings", "send_elsewhere"]
OFF_REASON = "이 연결은 꺼져 있습니다. 설정 › AI 연결에서 켜세요."
NO_CLAUDE_CONSENT = "Claude API로 데이터를 보내는 데 동의해야 사용할 수 있습니다."

health: dict[str, dict] = {}  # in memory only: id -> {state, reason, at, slow}
_times: dict[tuple, list] = {}
_running: dict[str, int] = {}
_waiting: dict[str, int] = {}


class ConnectionUnavailable(Exception):
    def __init__(self, refusal: dict):
        super().__init__(refusal["reason"])
        self.refusal = refusal


@dataclasses.dataclass
class Resolution:
    ok: bool
    choice: object  # backends.Choice
    level: str
    status: dict | None
    refusal: dict | None


def _b():
    from . import backends

    return backends


# --- settings v2 ----------------------------------------------------------------------------

def check_entry(id: str, value, strict: bool = True) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"connections.{id}: JSON 객체여야 합니다.")
    name, limit, enabled = value.get("name", ""), value.get("limit", LIMIT_DEFAULT), value.get("enabled", False)
    if not isinstance(enabled, bool) or not isinstance(name, str) or len(name) > 60:
        raise ValueError(f"connections.{id}: enabled 는 참/거짓, name 은 60자 이하 글자여야 합니다.")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= LIMIT_MOST):
        if strict:
            raise ValueError(f"connections.{id}: 동시에 처리할 수는 1~{LIMIT_MOST} 사이여야 합니다.")
        limit = default_limit(id)
    return {"enabled": enabled, "name": name.strip(), "limit": limit}


def default_limit(id: str) -> int | None:
    return APP_LIMIT if id in apps.ADAPTERS else LIMIT_DEFAULT


def check_runs(value, strict: bool = True) -> dict:
    """`runs`: how many model runs at once over every connection, whether a failed start may go on another
    connection ('자동 전환', off unless the person turns it on), and the order in which connections are tried."""
    out = {"max": MAX_ASKS, "auto_switch": False, "order": []}
    if value is None:
        return out
    if not isinstance(value, dict):
        if strict:
            raise ValueError("runs: JSON 객체여야 합니다.")
        return out
    most, auto, order = value.get("max", MAX_ASKS), value.get("auto_switch", False), value.get("order", [])
    if isinstance(most, bool) or not isinstance(most, int) or not 1 <= most <= MOST_ASKS:
        if strict:
            raise ValueError(f"동시에 실행할 수는 1~{MOST_ASKS} 사이여야 합니다.")
        most = MAX_ASKS
    if not isinstance(auto, bool):
        if strict:
            raise ValueError("자동 전환은 참/거짓이어야 합니다.")
        auto = False
    if not isinstance(order, list) or any(i not in _b().BACKENDS for i in order):
        if strict:
            raise ValueError("runs.order: 알 수 없는 연결이 있습니다.")
        order = [i for i in order if i in _b().BACKENDS] if isinstance(order, list) else []
    out = {"max": most, "auto_switch": auto, "order": [i for n, i in enumerate(order) if i not in order[:n]]}
    if value.get("model_order") is not None:
        from . import model_switch

        try:
            out["model_order"] = model_switch.check(value["model_order"])
        except ValueError:
            if strict:
                raise
            out.update(model_order=[], auto_switch=False)
    return out


def check_connections(value, strict: bool = True) -> dict:
    if not isinstance(value, dict):
        raise ValueError("connections: JSON 객체여야 합니다.")
    out = {}
    for id, item in value.items():
        if id not in _b().BACKENDS:
            if strict:
                raise ValueError(f"connections: 알 수 없는 연결 {id}")
            continue
        try:
            out[id] = check_entry(id, item, strict)
        except ValueError:
            if strict:
                raise
    return out


def check_pick(name: str, value, strict: bool = True) -> dict | None:
    if value is None:
        return None
    ok = (isinstance(value, dict) and value.get("connection") in _b().BACKENDS
          and not (name in UNATTENDED and value["connection"] in apps.ADAPTERS))
    if not ok:
        if strict:
            raise ValueError(f"features.{name}: 연결을 고르세요" + (" (앱 연결은 일괄 작업에 쓸 수 없습니다)." if name in UNATTENDED else "."))
        return None
    back = _b()
    model, effort = back.check_model(value.get("model"), value["connection"]), value.get("effort") or None
    if effort is not None and not (isinstance(effort, str) and back.EFFORT_ID.fullmatch(effort)):
        raise ValueError(f"features.{name}: 추론 강도가 잘못됐습니다.")
    if value["connection"] in apps.ADAPTERS and hasattr(apps.ADAPTERS[value["connection"]], "aliases"):
        apps.check_effort(apps.ADAPTERS[value["connection"]], effort)
    return {"connection": value["connection"], "model": model, "effort": effort}


def check_features(value, strict: bool = True) -> dict:
    out = {**{name: None for name in FEATURES}, "judge": {"connections": [], "votes": 1}}
    if not isinstance(value, dict):
        if strict:
            raise ValueError("features: JSON 객체여야 합니다.")
        return out
    for name in FEATURES:
        try:
            out[name] = check_pick(name, value.get(name), strict)
        except ValueError:
            if strict:
                raise
    judge = value.get("judge")
    if isinstance(judge, dict):
        ids = judge.get("connections", [])
        votes = judge.get("votes", 1)
        if (not isinstance(ids, list) or any(i not in _b().BACKENDS for i in ids) or votes not in (1, 3)
                or isinstance(votes, bool)):
            if strict:
                raise ValueError("features.judge: 연결 목록과 votes(1 또는 3)가 필요합니다.")
        else:
            out["judge"] = {"connections": [i for n, i in enumerate(ids) if i not in ids[:n]], "votes": votes}
    return out


def check_consent(value) -> dict | None:
    ok = isinstance(value, dict) and isinstance(value.get("at"), str) and isinstance(value.get("text"), int)
    return {"at": value["at"], "text": value["text"]} if ok else None


def complete(out: dict, id: str) -> bool:
    """Everything of this connection is already in place (a v1 file), so the switch is only one click."""
    back = _b()
    try:
        if id == direct.NAME:
            return not direct.problem(out[id])
        if id in apps.ADAPTERS:
            always = apps.always_run(apps.ADAPTERS[id])  # 0.8.10.2: no passed test needed to switch to it
            return bool(out[id].get("consent")) and (always or back.passed_before(out, id, out[id]["model"]))
        if id != "opencode":
            return False
        proof = back.latest_proof(out, back.key_of(back.Choice(id, out[id]["model"], "saved"), out))
        return bool(proof and proof["ok"])
    except Exception:
        return False


def finish(data: dict, out: dict, strict: bool = True) -> None:
    """Version 2 keys of `out` (a validated copy of `data`); a version 1 file is migrated, nothing else is changed."""
    back = _b()
    out["version"] = 2
    v2 = data.get("version") == 2 and isinstance(data.get("connections"), dict)
    if v2:
        out["connections"] = check_connections(data["connections"], strict)
        out["features"] = check_features(data.get("features", {}), strict)
        out["runs"] = check_runs(data.get("runs"), strict)
        legacy = data.get("legacy_connection")
        out["legacy_connection"] = legacy if legacy in back.BACKENDS else None
        consent = check_consent((data.get("claude_api") or {}).get("consent")) if isinstance(data.get("claude_api"), dict) else None
    else:
        saved = out["backend"]
        out["connections"] = {id: {"enabled": False, "name": "", "limit": default_limit(id)}
                              for id in back.BACKENDS if id != saved and complete(out, id)}
        out["features"], out["legacy_connection"] = check_features({}), saved
        out["runs"] = check_runs(None)
        consent = ({"at": dt.datetime.now().isoformat(timespec="seconds"), "text": CONSENT_TEXT}
                   if saved == "claude_api" else None)
    if out["backend"]:  # the default can never be off
        out["connections"][out["backend"]] = {**entry(out, out["backend"]), "enabled": True}
    if consent:
        out["claude_api"] = {**out["claude_api"], "consent": consent}


def entry(settings: dict, id: str) -> dict:
    default = {"enabled": False, "name": "", "limit": default_limit(id)}
    return {**default, **settings.get("connections", {}).get(id, {})}


def merge(settings: dict, backend, changes: dict) -> dict:
    """`connections` and `features` after the `changes` of an update (fields given replace; the default stays on)."""
    out = {}
    if "connections" in changes:
        given = check_connections({i: {**entry(settings, i), **v} for i, v in changes["connections"].items()
                                   if isinstance(v, dict)})
        if any(not v["enabled"] and i == backend for i, v in given.items()):
            raise ValueError("기본 연결은 끌 수 없습니다. 먼저 다른 연결을 기본으로 고르세요.")
        out["connections"] = {**settings["connections"], **given}
    if "features" in changes:
        out["features"] = {**settings["features"], **changes["features"]}
    if "runs" in changes:
        if not isinstance(changes["runs"], dict):
            raise ValueError("runs: JSON 객체여야 합니다.")
        out["runs"] = check_runs({**settings.get("runs", check_runs(None)), **changes["runs"]})
    return out


def backup_v1(path: Path) -> None:
    """Before the first save over a version 1 file: its text is kept once as settings.v1.json."""
    keep = path.with_name("settings.v1.json")
    try:
        if path.is_file() and not keep.exists() and '"version": 1' in path.read_text(encoding="utf-8")[:200]:
            keep.write_bytes(path.read_bytes())
            os.chmod(keep, 0o600)
    except OSError:
        pass


def default_id(settings: dict) -> str | None:
    return _b().choose(settings).backend


def enabled_ids(settings: dict) -> list[str]:
    default = default_id(settings)
    return ([default] if default else []) + [i for i in _b().BACKENDS if i != default and entry(settings, i)["enabled"]]


def limit_of(settings: dict, id: str) -> int:
    """How many runs of this connection at once: its own number, or the global one."""
    own = entry(settings, id)["limit"]
    return min(own, max_runs(settings)) if own else max_runs(settings)


def display_name(settings: dict, id: str) -> str:
    return entry(settings, id)["name"] or _b().LABELS.get(id, id)


def grant_consent(id: str) -> None:
    if id != "claude_api":
        raise ValueError("이 연결의 동의는 설정의 해당 항목에서 합니다.")
    back = _b()
    with back.settings_lock:
        settings, file_error = back.load_settings()
        if file_error:
            raise back.BackendError(file_error)
        settings["claude_api"]["consent"] = {"at": dt.datetime.now().isoformat(timespec="seconds"), "text": CONSENT_TEXT}
        back.save_settings(back.validate(settings))


# --- project and PC allow-list ---------------------------------------------------------------

def project_ai(project) -> dict:
    """`ai: {allowed, default}` of project.yaml; a wrong type means nothing is allowed (never wider)."""
    out = {"allowed": None, "default": None, "error": None}
    if project is None:
        return out
    try:
        data = yaml.safe_load(Path(project.config_path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return out
    ai = data.get("ai") if isinstance(data, dict) else None
    if ai is None:
        return out
    allowed, default = ai.get("allowed") if isinstance(ai, dict) else [], ai.get("default") if isinstance(ai, dict) else None
    if not isinstance(ai, dict) or not (allowed is None or isinstance(allowed, list) and all(isinstance(a, str) for a in allowed)):
        return {**out, "allowed": [], "error": "project.yaml 의 ai.allowed 형식이 잘못돼 어떤 연결도 쓰지 않습니다."}
    if isinstance(default, dict) and default.get("connection") in _b().BACKENDS:
        out["default"] = {k: default.get(k) or None for k in ("connection", "model", "effort")}
    elif default is not None:
        out["error"] = "project.yaml 의 ai.default 형식이 잘못됐습니다."
    out["allowed"] = list(allowed) if allowed is not None else None
    return out


def portable(settings: dict, id: str) -> str:
    host = direct.host_of(settings["direct"]["base_url"]) if id == direct.NAME else None
    return f"direct:{host}" if host else id


def allowed(settings: dict, project, id: str) -> tuple[bool, str | None]:
    names = {portable(settings, id), id}
    pc = [n.strip() for n in os.environ.get("ASKDB_CONNECTIONS", "").split(",") if n.strip()]
    if pc and not names & set(pc) and not (id == direct.NAME and "direct" in pc):
        return False, f"이 PC에서는 {', '.join(pc)} 연결만 쓰도록 제한돼 있습니다."
    ai = project_ai(project)
    if ai["allowed"] is not None and not names & set(ai["allowed"]) and not (id == direct.NAME and "direct" in ai["allowed"]):
        return False, ai["error"] or ("이 프로젝트에서는 " + (", ".join(ai["allowed"]) or "어떤 연결도") + " 만 씁니다.")
    return True, None


def find(settings: dict, name: str) -> str | None:
    """A connection by its id, or by the exact name the person gave it."""
    if name in _b().BACKENDS:
        return name
    return next((i for i in _b().BACKENDS if display_name(settings, i) == name), None)


def timing_key(choice) -> str:
    """Whose past times estimate a question: the connection, the model and, when chosen, the level."""
    return f"{choice.backend}|{choice.model or 'default'}" + (f"#{choice.variant}" if choice.variant else "")


def external_of(settings: dict, id: str) -> bool:
    if id == direct.NAME:
        host = direct.host_of(settings["direct"]["base_url"])
        address = direct.address_of(host) if host else None
        return bool(host) and not direct.is_loopback(host) and not (address is not None and address.is_private)
    return id == "claude_api" or id in apps.ADAPTERS


# --- status ---------------------------------------------------------------------------------

def choice_for(settings: dict, id: str, model=None, effort=None, source: str = "saved"):
    """The Choice of connection `id`: its own default model, replaced by `model`/`effort` where the connection takes them."""
    back = _b()
    base = back.choose({**settings, "backend": id})
    if id in apps.ADAPTERS and (model or effort):
        try:
            return back.app_pick(dataclasses.replace(base, source=source), model, effort)
        except ValueError:  # an obsolete stored model or level must not become a command argument
            return dataclasses.replace(base, source=source)
    if id in apps.ADAPTERS or id == "claude_api" or not (model or effort):
        return dataclasses.replace(base, source=source)
    return back.Choice(id, model or base.model, source, effort or None)


def classify(settings: dict, id: str, state: dict) -> str:
    """The one state word of what `backends.status_of` found."""
    back, reason = _b(), state["reason"]
    if state["ready"]:
        return "ready"
    if reason == back.NO_PROOF:
        return "untested"
    if id in apps.ADAPTERS:
        if reason == apps.NO_CONSENT:
            return "consent"
        if reason == apps.NOT_READY:
            detail, _ = back.app_problem(settings, id)
            return "login" if detail and ("로그인" in detail or detail == back.CLOUD_LOGIN) else "missing"
        return "missing"
    if id == direct.NAME:
        return {direct.CONSENT: "consent", direct.STALE: "login"}.get(reason, "missing")
    return "login" if id == "claude_api" and reason == back.NO_CREDENTIALS else "missing"


def status(settings: dict, id: str, model=None, project=None, file_error=None, choice=None) -> dict:
    back = _b()
    default = default_id(settings)
    choice = choice or choice_for(settings, id, model)
    ok, why = allowed(settings, project, id)
    base = {"connection": id, "chip": None, "slow": False, "slow_chip": None, "ready": False, "reason": None,
            "label": back.labels(choice, settings)[0], "name": display_name(settings, id), "model": choice.model,
            "model_label": back.labels(choice, settings)[1], "destination": back.destination_of(settings, id),
            "external": external_of(settings, id), "enabled": id == default or entry(settings, id)["enabled"],
            "default": id == default, "limit": limit_of(settings, id), "app": id in apps.ADAPTERS,
            "effort": choice.variant}

    def done(state: str, reason: str | None) -> dict:
        slow = state == "ready" and is_slow(id, choice.model)
        return {**base, "state": state, "chip": CHIPS[state], "ready": state == "ready", "slow": slow,
                "slow_chip": SLOW_CHIP if slow else None, "reason": f"{file_error} {reason}" if reason and file_error else reason}

    if not base["enabled"]:
        return done("off", OFF_REASON)
    if not ok:
        return done("blocked", why)
    if id == "claude_api" and id != default and not settings["claude_api"].get("consent"):
        return done("consent", NO_CLAUDE_CONSENT)
    state = back.status_of(settings, choice)
    return {**done(classify(settings, id, state), state["reason"]), "proof": state.get("proof")}


# --- resolve ----------------------------------------------------------------------------------

def refusal_of(settings: dict, project, feature, id, state: str, reason: str, level: str, label=None) -> dict:
    others = []
    for other in enabled_ids(settings):
        if other == id or (feature in UNATTENDED and other in apps.ADAPTERS):
            continue
        st = status(settings, other, project=project)
        if st["ready"]:
            others.append({"connection": other, "label": st["name"], "destination": st["destination"],
                           "external": st["external"], "model": st["model"]})
    return {"error": "connection_unavailable", "connection": id, "state": state, "reason": reason, "level": level,
            "label": label or (display_name(settings, id) if id else None), "others": others, "choices": list(CHOICES)}


def named_level(settings: dict, project, feature, node, request):
    """(level, connection, model, effort) of the first level that names a connection; None when none does."""
    if request and request.get("connection"):
        return "request", request["connection"], request.get("model"), request.get("effort")
    if node and (node.get("connection") or node.get("model") or node.get("effort")):
        return "chat", node.get("connection") or settings.get("legacy_connection") or default_id(settings), \
            node.get("model"), node.get("effort")
    pick = settings["features"].get(feature) if feature in FEATURES else None
    if pick:
        return "feature", pick["connection"], pick["model"], pick["effort"]
    if (given := project_ai(project)["default"]):
        return "project", given["connection"], given["model"], given["effort"]
    return None


def resolve(settings: dict, project=None, feature=None, node=None, request=None, file_error=None) -> Resolution:
    """What a piece of work uses: request, chat, feature, project default, the person's default. The result is
    checked and never repaired: a connection that cannot be used is a refusal, not another connection."""
    back = _b()
    found = named_level(settings, project, feature, node, request)
    if found is None:
        choice, level = back.choose(settings), "user"
        if choice.backend is None:
            state = back.status_of(settings, choice, file_error)
            return Resolution(False, choice, level, None, refusal_of(settings, project, feature, None, "missing", state["reason"], level))
        id = choice.backend
    else:
        level, id, model, effort = found
        if id not in back.BACKENDS:
            return Resolution(False, None, level, None, refusal_of(settings, project, feature, None, "missing", f"알 수 없는 연결입니다: {id}", level, str(id)))
        choice = choice_for(settings, id, model, effort)
    if feature in UNATTENDED and id in apps.ADAPTERS:
        return Resolution(False, choice, level, None, refusal_of(settings, project, feature, id, "unattended", apps.UNATTENDED, level))
    state = status(settings, id, project=project, file_error=file_error, choice=choice)
    if state["ready"]:
        return Resolution(True, choice, level, state, None)
    return Resolution(False, choice, level, state, refusal_of(settings, project, feature, id, state["state"], state["reason"], level))


def require(settings: dict, project=None, feature=None, node=None, request=None, file_error=None):
    result = resolve(settings, project, feature, node, request, file_error)
    if not result.ok:
        raise ConnectionUnavailable(result.refusal)
    return result.choice


def judge_candidates(settings: dict, project) -> list[str]:
    ids = settings["features"]["judge"]["connections"]
    return [i for i in ids if i not in apps.ADAPTERS and allowed(settings, project, i)[0]
            and (entry(settings, i)["enabled"] or i == default_id(settings)) and status(settings, i, project=project)["ready"]]


def refusal_text(refusal: dict) -> str:
    """The refusal as the terminal shows it: the reason, then the connections that could be chosen instead."""
    names = ", ".join(o["connection"] for o in refusal["others"])
    return refusal["reason"] + "\n" + (f"쓸 수 있는 다른 연결: {names} (--connection 으로 직접 고르세요. 자동으로 바꾸지 않습니다.)"
                                       if names else "쓸 수 있는 다른 연결이 없습니다.")


def describe(settings: dict, project=None) -> str:
    lines = []
    for id in _b().BACKENDS:
        st = status(settings, id, project=project)
        lines.append(f"{id}\t{st['chip']}{' · ' + SLOW_CHIP if st['slow'] else ''}\t{'기본' if st['default'] else '-'}\t"
                     f"동시 {st['limit']}\t{st['name']}")
    return "\n".join(lines)


# --- health, times, slots (memory only) ----------------------------------------------------------

def note_health(id: str, state: str, reason: str | None = None, slow: bool = False) -> None:
    health[id] = {"state": state, "reason": reason, "at": dt.datetime.now().isoformat(timespec="seconds"), "slow": slow}


def record_time(id: str, model, seconds: float) -> None:
    times = _times.setdefault((id, model or ""), [])
    times.append(float(seconds))
    del times[:-SLOW_SAMPLES]


def is_slow(id: str, model=None) -> bool:
    times = _times.get((id, model or ""), [])
    return bool(health.get(id, {}).get("slow") or times and statistics.median(times) > SLOW_SECONDS)


def max_asks() -> int:
    try:
        wanted = int(os.environ.get("ASKDB_MAX_ASKS", MAX_ASKS))
    except ValueError:
        return MAX_ASKS
    return min(MOST_ASKS, max(1, wanted))


def max_runs(settings: dict | None) -> int:
    """설정 › 대화 › '동시에 실행할 수' (default 20, at most 20); ASKDB_MAX_ASKS, when set, decides."""
    if os.environ.get("ASKDB_MAX_ASKS"):
        return max_asks()
    return ((settings or {}).get("runs") or {}).get("max") or MAX_ASKS


def try_acquire(settings: dict, id: str) -> bool:
    """A question may start when this connection and the whole PC both have room; the slot is then taken."""
    if _running.get(id, 0) >= limit_of(settings, id) or sum(_running.values()) >= max_asks():
        return False
    _running[id] = _running.get(id, 0) + 1
    return True


def release(id: str) -> None:
    _running[id] = max(0, _running.get(id, 0) - 1)


def set_waiting(id: str, n: int) -> None:
    _waiting[id] = max(0, n)


def slots(settings: dict | None = None) -> dict:
    settings = settings or _b().load_settings()[0]
    return {i: {"limit": limit_of(settings, i), "running": _running.get(i, 0), "waiting": _waiting.get(i, 0)}
            for i in _b().BACKENDS}


# --- what each connection did, kept across restarts (connections-state.json) -------------------------
# No test is needed before a connection is used: a passing real use marks it checked, a failing one keeps the
# reason and the fix. Nothing of the question, the answer or the account is written here.

_state_lock = threading.Lock()
_state: dict | None = None
USAGE_KEYS = ("runs", "ok", "failed", "tokens_in", "tokens_out", "seconds")
RATE_LIMIT = re.compile(r"\b429\b|\b529\b|rate.?limit|too many requests|quota|overloaded|요청 제한|사용 한도|혼잡", re.I)
FIXES = (  # (pattern of the reason, what the person can do), first match wins
    (RATE_LIMIT, "사용 한도나 요청 제한에 걸렸습니다. 잠시 뒤 다시 하거나 다른 연결로 보내세요."),
    (re.compile(r"로그인|login|unauthori[sz]ed|\b401\b|\b403\b|인증", re.I), "터미널에서 그 프로그램에 다시 로그인한 뒤 질문하세요."),
    (re.compile(r"동의|consent", re.I), "설정 › AI 연결 › 자세히에서 전송 동의를 하세요."),
    (re.compile(r"찾지 못|not found|설치|실행 파일", re.I), "설정 › AI 연결 › 자세히에서 설치 방법과 실행 파일 경로를 확인하세요."),
    (re.compile(r"proxy|프록시|connect|연결할 수 없|timed? ?out|network|ssl|certificate|인증서", re.I),
     "네트워크·프록시 설정(설정 › 네트워크)과 주소를 확인하세요."),
    (re.compile(r"모델|model", re.I), "설정 › AI 연결에서 다른 모델을 고르거나 모델 이름을 확인하세요."),
)
GENERIC_FIX = "설정 › AI 연결에서 확인하기를 눌러 무엇이 문제인지 보세요."


def state_path() -> Path:
    return _b().settings_path().with_name("connections-state.json")


def _blank() -> dict:
    return {"checked_at": None, "last_ok_at": None, "error": None, "usage": {k: 0 for k in USAGE_KEYS}}


_state_at: list = [None]  # the file `_state` was read from (a test or a moved settings folder reads another)


def _load_state() -> dict:
    global _state
    if _state is None or _state_at[0] != state_path():
        _state_at[0] = state_path()
        try:
            raw = json.loads(state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        _state = {}
        for id, item in (raw.items() if isinstance(raw, dict) else ()):
            if id in _b().BACKENDS and isinstance(item, dict):
                usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
                error = item.get("error") if isinstance(item.get("error"), dict) else None
                _state[id] = {**_blank(), **{k: item.get(k) for k in ("checked_at", "last_ok_at") if isinstance(item.get(k), str)},
                              "error": error and {k: str(error.get(k) or "")[:500] for k in ("reason", "fix", "at")},
                              "usage": {k: usage.get(k) if isinstance(usage.get(k), (int, float)) else 0 for k in USAGE_KEYS}}
    return _state


def _save_state() -> None:
    path = state_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
        with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", newline="\n") as file:
            json.dump(_state, file, ensure_ascii=False, indent=1)
        os.replace(temp, path)
    except OSError:
        pass  # a full disk: the counters stay in memory


def forget_state() -> None:
    """Tests and a changed settings folder: read the file again when next needed."""
    global _state
    with _state_lock:
        _state = None
    _backoff.clear()
    from . import model_switch

    model_switch.clear()


def state_of(id: str) -> dict:
    with _state_lock:
        item = _load_state().get(id) or _blank()
        return json.loads(json.dumps(item))


def fix_for(reason: str | None) -> str | None:
    if not reason:
        return None
    return next((fix for pattern, fix in FIXES if pattern.search(reason)), GENERIC_FIX)


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def note_use(id: str | None, ok: bool, reason: str | None = None, tokens_in: int = 0, tokens_out: int = 0,
             seconds: float = 0.0, counted: bool = True) -> None:
    """After a real use: a pass marks the connection checked and clears its error; a failure keeps the reason
    and the fix. `counted`: the run reached the connection (a stop before it started is not counted)."""
    if id not in _b().BACKENDS:
        return
    with _state_lock:
        item = _load_state().setdefault(id, _blank())
        if counted:
            usage = item["usage"]
            usage["runs"] += 1
            usage["ok" if ok else "failed"] += 1
            usage["tokens_in"] += int(tokens_in or 0)
            usage["tokens_out"] += int(tokens_out or 0)
            usage["seconds"] = round(usage["seconds"] + float(seconds or 0), 1)
        if ok:
            item["checked_at"] = item["last_ok_at"] = now()
            item["error"] = None
        elif reason:
            item["error"] = {"reason": reason[:500], "fix": fix_for(reason), "at": now()}
        _save_state()
    if ok:
        _backoff.pop(id, None)
        note_health(id, "ready")
    elif reason:
        note_health(id, "error", reason)


def note_checked(id: str, ok: bool, reason: str | None = None) -> None:
    """A '확인하기' that ended: the same marks as a real use, without counting a run."""
    note_use(id, ok, reason, counted=False)


# --- rate-limit back-off, per connection: one connection that is limited never holds back the others ------

_backoff: dict[str, dict] = {}  # id -> {"until": epoch, "streak": n}
BACKOFF_FIRST, BACKOFF_MOST = 30.0, 600.0


def rate_limited(reason: str | None) -> bool:
    return bool(reason and RATE_LIMIT.search(reason))


def back_off(id: str, at: float | None = None) -> float:
    import time

    at = time.time() if at is None else at
    old = _backoff.get(id)
    streak = old["streak"] + 1 if old and old["until"] > at - BACKOFF_MOST else 0
    until = at + min(BACKOFF_FIRST * 2 ** min(streak, 10), BACKOFF_MOST)
    _backoff[id] = {"until": until, "streak": streak}
    return until


def backoff_until(id: str, at: float | None = None) -> float | None:
    import time

    item = _backoff.get(id)
    at = time.time() if at is None else at
    return item["until"] if item and item["until"] > at else None


# --- the screen's three words, the card, the purpose of a piece of work ------------------------------------

def level_of(card: dict) -> str:
    """사용 가능 / 확인 필요 / 오류 / 꺼짐 of a status: a usable connection whose last real use failed is 오류 with
    the reason (it can still be used: the next pass clears it)."""
    state = card["state"]
    if state == "off":
        return "off"
    if state == "ready":
        return "error" if card.get("error") else "ok"
    if state in ("untested", "login", "consent"):
        return "check"
    return "error"


def card(settings: dict, id: str, project=None, file_error=None) -> dict:
    st = status(settings, id, project=project, file_error=file_error)
    kept = state_of(id)
    error = kept["error"] if st["ready"] else None
    order = run_order(settings)
    until = backoff_until(id)
    out = {**st, "kind": id, "error": error, "checked": bool(kept["checked_at"]), "checked_at": kept["checked_at"],
           "usage": kept["usage"], "limit": entry(settings, id)["limit"], "limit_effective": limit_of(settings, id),
           "order": order.index(id) if id in order else len(order),
           "backoff_until": dt.datetime.fromtimestamp(until).isoformat(timespec="seconds") if until else None,
           "running": _running.get(id, 0), "waiting": _waiting.get(id, 0)}
    out["level"] = level_of(out)
    out["level_chip"] = LEVEL_CHIPS[out["level"]]
    if out["level"] == "error" and error:
        out["reason"], out["fix"] = error["reason"], error["fix"]
    else:
        out["fix"] = fix_for(out["reason"]) if out["level"] in ("check", "error") else None
    return out


def run_order(settings: dict) -> list[str]:
    """The order connections are tried in: the person's order, then the default, then the rest."""
    given = [i for i in (settings.get("runs") or {}).get("order", []) if i in _b().BACKENDS]
    return given + [i for i in enabled_ids(settings) if i not in given] + [i for i in _b().BACKENDS
                                                                           if i not in given and i not in enabled_ids(settings)]


def auto_switch(settings: dict) -> bool:
    return bool((settings.get("runs") or {}).get("auto_switch"))


def fallbacks(settings: dict, project, feature, tried: list[str]) -> list[str]:
    """'자동 전환': the connections a failed start may go on, in order: turned on, allowed here, usable now (which
    includes their consent: never one whose consent is missing), not waiting on a rate limit, not an app for
    unattended work. Empty unless the person turned '자동 전환' on."""
    if not auto_switch(settings):
        return []
    out = []
    for id in run_order(settings):
        if id in tried or not (entry(settings, id)["enabled"] or id == default_id(settings)):
            continue
        if feature in UNATTENDED and id in apps.ADAPTERS:
            continue
        if backoff_until(id) or not status(settings, id, project=project)["ready"]:
            continue
        out.append(id)
    return out


def purpose_pick(settings: dict, purpose: str) -> dict | None:
    feature, features = PURPOSES.get(purpose), (settings or {}).get("features") or {}
    if feature == "judge":
        ids = (features.get("judge") or {}).get("connections") or []
        return {"connection": ids[0], "model": None, "effort": None} if ids else None
    return features.get(feature) if feature else None


def set_purposes(given: dict) -> dict:
    """{purpose: pick | None} of the screen as `features` changes."""
    if not isinstance(given, dict) or any(k not in PURPOSES for k in given):
        raise ValueError("용도별 연결: 알 수 없는 용도가 있습니다.")
    out = {}
    for purpose, pick in given.items():
        feature = PURPOSES[purpose]
        if feature == "judge":
            if pick is not None and (not isinstance(pick, dict) or pick.get("connection") not in _b().BACKENDS):
                raise ValueError("판정: 연결을 고르세요.")
            out["judge"] = {"connections": [pick["connection"]] if pick else [], "votes": 1}
        else:
            out[feature] = check_pick(feature, pick)
    return out


def current_for(purpose: str, project=None):
    """(settings, choice, status) of a piece of work of `purpose` ("chat", "wiki", "image", "summary", "judge"):
    the purpose's own connection when the person set one in 용도별 연결, else exactly `backends.current()`."""
    back = _b()
    settings, file_error = back.load_settings()
    pick = purpose_pick(settings, purpose)
    if not pick or pick["connection"] == default_id(settings) and not (pick.get("model") or pick.get("effort")):
        return back.current()
    choice = choice_for(settings, pick["connection"], pick.get("model"), pick.get("effort"))
    st = status(settings, pick["connection"], project=project, file_error=file_error, choice=choice)
    state = back.status_of(settings, choice, file_error) if st["ready"] else {
        **back.status_of(settings, choice, file_error), "ready": False, "reason": st["reason"]}
    return settings, choice, state


def entry_connection(settings: dict, choice, switched_from: dict | None = None) -> dict:
    """What an answer stores of the connection that answered (근거 shows it): never a key, a path or an account."""
    id = getattr(choice, "connection", None) or getattr(choice, "backend", None)
    if id not in _b().BACKENDS:
        return {}
    out = {"id": id, "kind": id, "label": display_name(settings, id), "external": external_of(settings, id)}
    if id == direct.NAME and (host := direct.host_of(settings["direct"]["base_url"])):
        out["host"] = host
    if switched_from:
        out["switched_from"] = switched_from
        out["requested_model"] = getattr(choice, "model", None)
    return out
