"""Optional ordered model choices, consulted only after a safe-to-repeat failed start.

None keeps the original connection order. An explicit list (even empty) is exhaustive.
No action here retries a query, enables an account, grants consent or changes a default.
"""
from __future__ import annotations

import math
import re
import time

from . import apps, backends, connections

COOLDOWN = 600
MAX_STEPS = 32
REASONS = {"missing": "모델 없음", "access": "접근·권한 오류", "limit": "한도 도달",
           "timeout": "시간 초과", "empty": "빈 응답", "login": "로그인 실패", "start": "기타 시작 실패"}
_rest: dict[tuple, tuple[float, str]] = {}


def clear() -> None:
    _rest.clear()


def check(value) -> list | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_STEPS:
        raise ValueError(f"모델별 전환 순서는 {MAX_STEPS}개까지입니다.")
    out, pairs = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"connection", "model", "enabled", "unattended", "when"}:
            raise ValueError("전환할 연결과 모델을 골라 주세요.")
        name = item.get("connection")
        if not isinstance(name, str) or name not in backends.BACKENDS:
            raise ValueError("알 수 없는 연결입니다.")
        model = backends.check_model(item.get("model"), name)
        if model and (name == "claude_api" or name in apps.ADAPTERS and not hasattr(apps.ADAPTERS[name], "aliases")):
            raise ValueError("이 연결은 앱 기본 모델만 쓸 수 있습니다.")
        if (name, model) in pairs:
            raise ValueError("같은 연결과 모델이 두 번 있습니다.")
        pairs.add((name, model))
        enabled, unattended = item.get("enabled", True), item.get("unattended", False)
        if type(enabled) is not bool or type(unattended) is not bool or (unattended and name in apps.ADAPTERS):
            raise ValueError("전환 사용 또는 무인 작업 설정을 확인하세요.")
        when = item.get("when", list(REASONS))
        if not isinstance(when, list) or any(not isinstance(k, str) or k not in REASONS for k in when):
            raise ValueError("전환 조건을 확인하세요.")
        out.append(dict(connection=name, model=model, enabled=enabled, unattended=unattended,
                        when=list(dict.fromkeys(when))))
    return out


def steps(settings):
    return (settings.get("runs") or {}).get("model_order")


def reason_of(error):
    text = str(error or "").lower()
    if re.search(r"로그인|인증 실패|unauthenticated|unauthorized|sign[ -]?in|log[ -]?in|invalid.api.key|\b401\b", text):
        return "login"
    if connections.rate_limited(text) or re.search(r"quota|한도|rate.limit|\b429\b", text):
        return "limit"
    if re.search(r"model.not.found|unknown model|no such model|모델.{0,8}(없|찾)|없는 모델|\b404\b", text):
        return "missing"
    if re.search(r"timeout|timed out|시간 초과|응답 시간|제한 시간", text):
        return "timeout"
    if re.search(r"권한|접근|forbidden|denied|permission|\b403\b", text):
        return "access"
    if re.search(r"empty|빈 응답|응답.{0,4}비어", text):
        return "empty"
    return "start"


def key(choice):
    return choice.backend, choice.model


def remaining(choice):
    until, _ = _rest.get(key(choice), (0, ""))
    return max(0, math.ceil(until - time.monotonic()))


def reason_blocked(settings, project, step, choice, unattended=False, pictures=0):
    name = choice.backend
    if not step["enabled"]:
        return "이 칸을 껐습니다."
    if unattended and (not step["unattended"] or name in apps.ADAPTERS):
        return "무인 작업에서 허용되지 않았습니다."
    if name == "direct" and choice.model and choice.model not in settings["direct"].get("models", []):
        return "이 연결에 등록하지 않은 모델입니다."
    if remaining(choice):
        return "쉬는 중"
    if connections.backoff_until(name):
        return "연결 한도 도달"
    state = connections.status(settings, name, project=project, choice=choice)
    if not state["ready"]:
        return state["reason"] or "연결을 사용할 수 없습니다."
    if state.get("proof") == "failed" and name not in settings.get("proof_override", []):
        return "이 모델의 마지막 연결 테스트가 실패했습니다."
    if pictures:
        support = backends.image_support(settings, choice, backends.cached_catalog(settings) if name == "opencode" else None)
        if not support["ok"]:
            return support["reason"]
        return backends.too_many_pictures(settings, choice, pictures)
    return None


def choose(settings, project, tried, error, *, unattended=False, pictures=0, cooling=False):
    """The next usable choice, or None. A failed login/quota is shared by all models of an account."""
    order = steps(settings)
    if not connections.auto_switch(settings) or order is None or not tried:
        return None
    current = tried[-1]
    reason = reason_of(error)
    now = time.monotonic()
    if cooling:
        reason = _rest.get(key(current), (0, "start"))[1]
    else:
        for pair, (until, _) in list(_rest.items()):
            if until <= now:
                _rest.pop(pair, None)
        _rest[key(current)] = (now + COOLDOWN, reason)
    seen = {key(c) for c in tried}
    accounts = {c.backend for c in tried if _rest.get(key(c), (0, ""))[1] in ("login", "limit")}
    start = 0
    candidates = [(step, connections.choice_for(settings, step["connection"], step["model"])) for step in order]
    for index, (step, choice) in enumerate(candidates):
        if key(choice) == key(current):
            if reason not in step["when"]:
                return None
            start = index + 1
            break
    for step, choice in candidates[start:]:
        if key(choice) in seen or choice.backend in accounts:
            continue
        if reason_blocked(settings, project, step, choice, unattended, pictures) is None:
            return choice
    return None


def display(settings, project=None):
    rows = []
    for step in steps(settings) or []:
        choice = connections.choice_for(settings, step["connection"], step["model"])
        rows.append(dict(step, remaining=remaining(choice), reason=reason_blocked(settings, project, step, choice)))
    return rows if steps(settings) is not None else None


def passing(settings, project=None):
    """Fill from the last test per model. Failure after success invalidates the earlier success."""
    found, seen = [], set()
    for proof in reversed(settings.get("proofs", [])):
        name, model = proof.get("backend"), proof.get("model")
        if (name, model) in seen:
            continue
        seen.add((name, model))
        if not proof.get("ok") or name not in backends.BACKENDS:
            continue
        try:
            step = check([{"connection": name, "model": model}])[0]
        except ValueError:
            continue
        choice = connections.choice_for(settings, name, model)
        if reason_blocked(settings, project, step, choice) is None:
            found.append(step)
        if len(found) == MAX_STEPS:
            break
    return found


def switched(settings, current, error, earlier=None):
    entry = {"id": current.backend, "label": connections.display_name(settings, current.backend),
             "model": current.model, "reason": backends.redact(str(error or ""))[:300]}
    history = (earlier or {}).get("steps") or ([earlier] if earlier else [])
    return {**(earlier or entry), "steps": [*history, entry]}
