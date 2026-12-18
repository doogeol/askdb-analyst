"""The rules of the "app" connections: the CLI of a vendor that the person signed in to themselves, on
their own PC (docs/design-cli-backends.md §12). Nothing of one vendor is here; `cli_claude` and
`cli_codex` hold that. Running them is `backends`' job.

The rules: they exist only in the desktop edition and can be switched off for a PC; a credential put
in by the environment refuses them; nothing runs before the person's consent for this vendor, this
kind of sign-in and this text; and only work a person just asked for by a click goes through them.
"""
from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import os
import re
from pathlib import Path

from . import cli_claude, cli_codex, osdep

ADAPTERS = {adapter.NAME: adapter for adapter in (cli_claude, cli_codex)}
TEXT_VERSION = 1  # of the consent text below; raising it voids every consent
LABEL = "앱 연결"  # what is shown outside the connection settings: no vendor's name
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}")  # never starts with "-": it is an argument
DESTINATION = ("질문, 관련 문서 조각과 조회 결과는 이 PC에 설치된 앱을 거쳐 외부 AI 서비스로 전송됩니다. "
               "자세한 내용은 설정 › AI 연결에서 확인하세요.")
NOT_READY = "앱 연결을 지금 쓸 수 없습니다. 설정 › AI 연결에서 이유를 확인하세요."
SERVER_EDITION = "서버판에서는 앱 연결을 쓸 수 없습니다. 각자 자신의 PC에서 사용하세요."
LOCKED = "이 PC에서는 앱 연결이 꺼져 있습니다 (ASKDB_EXTERNAL_APPS=off)."
NO_DESKTOP = "화면이 있는 본인 PC에서만 쓸 수 있습니다. 원격 접속이나 서비스로 실행한 askdb에서는 쓰지 않습니다."
NETWORK_HOME = ("이 앱의 설정 폴더가 네트워크 드라이브에 있어 사용할 수 없습니다. 본인 PC의 계정만 씁니다. "
                "해결: 앱의 설정 폴더를 이 PC의 로컬 디스크로 옮기세요(위치는 설정 › AI 연결에 나옵니다).")
INJECTED = ("이 연결은 본인이 직접 로그인한 계정으로만 씁니다. 환경 변수 {name}이(가) 설정되어 있어 "
            "사용할 수 없습니다. 해결: 이 변수를 지우고(Windows: 시스템 › 환경 변수, 또는 askdb를 실행한 터미널) "
            "askdb를 다시 시작하세요. Claude Code 안에서 askdb를 실행했다면 일반 터미널이나 바로 가기로 실행하세요.")
UNATTENDED = ("앱 연결은 화면에서 직접 누른 질문과 AI 작업에만 씁니다. 일괄 실행과 터미널 실행은 설정 › AI 연결 › "
              "'더 넓게 쓰기'에서 기능별로 켠 경우에만 씁니다.")
LOGGED_OUT = "앱의 로그인이 풀렸습니다. 터미널에서 다시 로그인한 뒤 설정 › AI 연결에서 ‘다시 확인’을 누르세요."
NO_CONSENT = "설정 › AI 연결에서 데이터 전송에 동의해야 사용할 수 있습니다."
POLICY_FILE = "external-apps-off.txt"  # beside the packaged program: its presence switches the feature off
BOXES = (("own", "이 계정은 내 계정이며 다른 사람과 함께 쓰지 않습니다."),
         ("company", "내부 데이터를 이 계정으로 보내도 되는지 확인했습니다."),
         ("training", "학습 사용 설정을 확인했습니다."))
LOGIN_WORDS = {"plan": "개인 요금제 계정", "org": "조직 계정", "api_key": "API 키 로그인", "cloud": "클라우드 계정",
               "none": "로그인 안 됨", "unknown": "로그인 종류를 알 수 없음"}
PERSONAL_WARNING = "개인 요금제 계정입니다. 내부 데이터 전송이 허용되는지 확인하세요."

_server = False  # set once by a process that serves people who are not at this PC
# What the work in this context is for: "click" (a person just asked, on the screen), or one of the wider
# uses of app_usage.FEATURES that the person switched on; None: nothing that may use an app connection.
_purpose: contextvars.ContextVar[str | None] = contextvars.ContextVar("askdb_app_purpose", default=None)


def server_edition(on: bool = True) -> None:
    global _server
    _server = on


def unavailable() -> str | None:
    """Why this askdb does not offer app connections at all."""
    if _server:
        return SERVER_EDITION
    folder = osdep.program_dir()
    off = os.environ.get("ASKDB_EXTERNAL_APPS", "").strip().lower() in ("off", "0", "false", "no")
    return LOCKED if off or folder is not None and os.path.exists(folder / POLICY_FILE) else None


@contextlib.contextmanager
def purpose(name: str):
    """Marks what the work inside is for; tasks started inside inherit it."""
    token = _purpose.set(name)
    try:
        yield
    finally:
        _purpose.reset(token)


def clicked():
    """Marks the work inside as asked for by a person just now."""
    return purpose("click")


def attended() -> bool:
    return _purpose.get() == "click"


def current_purpose() -> str | None:
    return _purpose.get()


def injected(adapter) -> str | None:
    """The first variable of the environment that hands the app a credential or a destination."""
    pattern = getattr(adapter, "BANNED_PATTERN", None)
    return next((name for name in (*adapter.BANNED_ENV, *sorted(os.environ)) if os.environ.get(name)
                 and (name in adapter.BANNED_ENV or pattern is not None and pattern.fullmatch(name))), None)


# --- the company environment: address and credential variables, used only with an informed consent ------

ENV_VERSION = 1  # of the environment consent's words; raising it asks again
ENV_PENDING = ("이 PC의 환경 변수({names})가 이 연결의 주소나 인증 정보를 정합니다. 설정 › AI 연결에서 내용을 확인하고 "
               "'이 환경 그대로 사용'을 눌러야 씁니다.")
ENV_CHANGED = ("환경 변수가 동의한 때와 달라졌습니다({what}). 설정 › AI 연결에서 다시 확인하고 "
               "'이 환경 그대로 사용'을 눌러 주세요.")
CREDENTIAL = re.compile(r".*(KEY|TOKEN|SECRET|HEADERS|AUTH|FILE_DESCRIPTOR|PASSWORD|CREDENTIALS).*")
LOOPBACK = re.compile(r"localhost|127(?:\.\d{1,3}){3}|::1", re.IGNORECASE)
# Used by a cloud route that a USE_* switch turns on; listed (names only) only when such a switch is set.
ROUTE_NAMES = re.compile(r"AWS_(ACCESS_KEY_ID|SECRET_ACCESS_KEY|SESSION_TOKEN|PROFILE|REGION|DEFAULT_REGION)"
                         r"|GOOGLE_APPLICATION_CREDENTIALS|CLOUD_ML_REGION|ANTHROPIC_VERTEX_PROJECT_ID"
                         r"|AZURE_\w*|ANTHROPIC_FOUNDRY_\w*")
ROUTES = {"BEDROCK": "AWS Bedrock", "VERTEX": "Google Vertex AI", "FOUNDRY": "Microsoft Foundry",
          "ANTHROPIC_AWS": "Anthropic on AWS", "MANTLE": "Mantle", "GATEWAY": "게이트웨이"}


def origin_of(value: str) -> str | None:
    """scheme://host[:port] of an address, nothing else (no user, password, path or query); None if unreadable."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(value).strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host or not re.fullmatch(r"[A-Za-z0-9._:-]+", host):
        return None
    host = f"[{host}]" if ":" in host else host.lower()
    return f"{parts.scheme.lower()}://{host}" + (f":{port}" if port else "")


def loopback(origin: str) -> bool:
    from urllib.parse import urlsplit
    try:
        return bool(LOOPBACK.fullmatch(urlsplit(origin).hostname or ""))
    except ValueError:
        return False


def env_names(adapter) -> list[str]:
    """The names (never the values) of the set variables that give the app an address, a route or a credential."""
    pattern = getattr(adapter, "BANNED_PATTERN", None)
    names = {name for name in os.environ if os.environ.get(name) and (
        name in adapter.BANNED_ENV or pattern is not None and pattern.fullmatch(name))}
    if any("_USE_" in name for name in names):
        names |= {name for name in os.environ if os.environ.get(name) and ROUTE_NAMES.fullmatch(name)}
    return sorted(names)


def env_origins(adapter, names: list[str]) -> list[str]:
    """Where the app sends with this environment: the address variables' origins, a cloud route, or the
    vendor's own address. Only the address variables' values are read, and only for their origin."""
    out = []
    for name in names:
        if name.endswith(("BASE_URL", "SERVER_URL", "OAUTH_URL")):
            out.append(origin_of(os.environ.get(name, "")) or f"읽을 수 없는 주소({name})")
        elif "UNIX_SOCKET" in name:
            out.append("unix socket")
        elif "_USE_" in name:
            out.append(next((label for key, label in ROUTES.items() if name.endswith("_USE_" + key)), name))
    return sorted(set(out)) or [getattr(adapter, "DEFAULT_ORIGIN", adapter.VENDOR)]


def env_state(adapter) -> dict | None:
    """What the card shows and the consent binds to; None when no such variable is set."""
    names = env_names(adapter)
    managed, managed_origins = managed_of(adapter)
    if not names and not managed:
        return None
    origins = sorted(set(env_origins(adapter, names) if names else []) | set(managed_origins)) \
        or [getattr(adapter, "DEFAULT_ORIGIN", adapter.VENDOR)]
    credentials = [name for name in names if CREDENTIAL.fullmatch(name)]
    credentials += [name for name in managed if not name.endswith(("BASE_URL", "SERVER_URL"))]
    names = sorted(names + managed)
    warnings = []
    if credentials:
        warnings.append("이 키/토큰으로 요금이 부과되고 조직 정책이 적용됩니다.")
    for origin in origins:
        if origin.startswith("http://") and not loopback(origin):
            warnings.append(f"{origin} 는 암호화되지 않은 주소(http)입니다. 전송 내용이 네트워크에서 보일 수 있습니다.")
    return {"names": names, "origins": origins, "credentials": credentials, "warnings": warnings}


def always_run(adapter) -> bool:
    """docs/claude-always-run.md: no probe or condition of askdb's own keeps this app from running."""
    return bool(getattr(adapter, "ALWAYS_RUN", False))


def managed_of(adapter) -> tuple[list[str], list[str]]:
    """What the PC's managed settings hand an always-run app (names, origins): a consent, not a refusal."""
    route = getattr(adapter, "managed_route", None)
    return route() if always_run(adapter) and route else ([], [])


def env_text(state: dict) -> str:
    return (f"질문, 관련 문서 조각과 조회 결과가 {', '.join(state['origins'])} 로 전송됩니다"
            + (" (이 변수들의 인증 정보로)" if state["credentials"] else "") + ". askdb는 비밀값을 읽거나 복사·저장·"
            "기록·표시하지 않고, 본인의 터미널에서와 똑같이 앱이 이 변수들을 그대로 물려받게만 합니다.")


def check_env_consent(value) -> dict | None:
    if (isinstance(value, dict) and type(value.get("version")) is int and isinstance(value.get("at"), str)
            and all(isinstance(value.get(k), list) and all(isinstance(x, str) and len(x) <= 300 for x in value[k])
                    for k in ("names", "origins"))):
        return {key: value[key] for key in ("names", "origins", "at", "version")}
    return None


def new_env_consent(state: dict) -> dict:
    return {"names": list(state["names"]), "origins": list(state["origins"]),
            "at": dt.datetime.now().isoformat(timespec="seconds"), "version": ENV_VERSION}


def env_problem(adapter, consent: dict | None) -> str | None:
    """Why the company environment keeps this app from running: no consent, or a consent to another one."""
    state = env_state(adapter)
    if state is None:
        return None
    if consent and consent.get("version") == ENV_VERSION and consent.get("names") == state["names"] \
            and consent.get("origins") == state["origins"]:
        return None
    if consent:
        what = [f"변수 {', '.join(sorted(set(state['names']) ^ set(consent.get('names') or [])))}"] \
            if state["names"] != consent.get("names") else []
        what += ["전송 주소"] if state["origins"] != consent.get("origins") else []
        return ENV_CHANGED.format(what=", ".join(what) or "동의 문구")
    return ENV_PENDING.format(names=", ".join(state["names"][:6]))


def env_active(adapter, consent: dict | None) -> bool:
    """The app runs with the company environment the person agreed to."""
    return env_state(adapter) is not None and env_problem(adapter, consent) is None


def refusal(adapter, env_consent: dict | None = None) -> str | None:
    """Why nothing of this app may be started, not even its `--version`."""
    if reason := unavailable():
        return reason
    if reason := env_problem(adapter, env_consent):
        return reason
    if always_run(adapter):  # a display, a local settings folder, readable managed settings: not asked
        return None
    if not osdep.has_display() or os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return NO_DESKTOP
    if osdep.volume_kind(Path(adapter.home())) == "remote":
        return NETWORK_HOME
    managed = getattr(adapter, "managed_problem", None)
    return managed() if managed else None


# --- settings ---------------------------------------------------------------------------------

def defaults() -> dict:
    return {"model": None, "effort": None, "consent": None, "bin": None, "env": None, "found": None}


def check_found(value) -> dict | None:
    """How a saved executable was found by askdb itself (shell discovery): the method key and when."""
    if isinstance(value, dict) and isinstance(value.get("method"), str) and re.fullmatch(r"[a-z_]{1,30}", value["method"]) \
            and isinstance(value.get("at"), str) and len(value["at"]) <= 40:
        out = {"method": value["method"], "at": value["at"]}
        if isinstance(value.get("replaced"), str) and len(value["replaced"]) <= 1000:
            out["replaced"] = value["replaced"]
        return out
    return None


def check_bin(value) -> str | None:
    """The executable the person named: an absolute path (checked further when it is set)."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value) <= 1000 and not re.search(r"[\x00-\x1f]", value) and os.path.isabs(value):
        return value
    raise ValueError("실행 파일 경로는 전체 경로(예: C:\\Users\\…\\claude.exe)여야 합니다.")


def check_model(value, adapter=None) -> str | None:
    """`adapter.MODEL_FORMAT` (Claude Code: lower-case, 2 to 80 characters) is stricter than the general spelling."""
    if value is None or value == "":
        return None
    strict = getattr(adapter, "MODEL_FORMAT", None)
    if strict is not None:
        if isinstance(value, str) and strict.fullmatch(value):
            return value
        raise ValueError(adapter.MODEL_RULE)
    if isinstance(value, str) and MODEL_ID.fullmatch(value):
        return value
    raise ValueError("모델 ID는 영문·숫자와 . _ : / @ - 로 200자까지이며 - 로 시작할 수 없습니다.")


def check_effort(adapter, value) -> str | None:
    if value is None or value == "":
        return None
    if value in adapter.EFFORTS:
        return value
    raise ValueError(f"추론 강도는 {', '.join(adapter.EFFORTS)} 중 하나입니다.")


def check_consent(value) -> dict | None:
    if (isinstance(value, dict) and isinstance(value.get("backend"), str) and value.get("login") in LOGIN_WORDS
            and isinstance(value.get("at"), str) and type(value.get("version")) is int):
        return {key: value[key] for key in ("backend", "login", "at", "version")}
    return None


def check_section(adapter, data: dict) -> dict:
    return {"model": check_model(data.get("model"), adapter), "effort": check_effort(adapter, data.get("effort")),
            "consent": check_consent(data.get("consent")), "bin": check_bin(data.get("bin")),
            "env": check_env_consent(data.get("env")), "found": check_found(data.get("found"))}


def load_section(adapter, data) -> dict:
    """Like `check_section`, but a damaged field means its default."""
    out, data = defaults(), data if isinstance(data, dict) else {}
    with contextlib.suppress(ValueError):
        out["model"] = check_model(data.get("model"), adapter)
    with contextlib.suppress(ValueError):
        out["effort"] = check_effort(adapter, data.get("effort"))
    out["consent"] = check_consent(data.get("consent"))
    with contextlib.suppress(ValueError):
        out["bin"] = check_bin(data.get("bin"))
    out["env"] = check_env_consent(data.get("env"))
    out["found"] = check_found(data.get("found"))
    return out


def new_consent(adapter, login: str) -> dict:
    return {"backend": adapter.NAME, "login": login, "at": dt.datetime.now().isoformat(timespec="seconds"),
            "version": TEXT_VERSION}


def consented(adapter, section: dict, login: str) -> bool:
    consent = section.get("consent")
    if not (consent and consent["backend"] == adapter.NAME and consent["version"] == TEXT_VERSION):
        return False
    if consent["login"] == login:
        return True
    # Always-run: a sign-in probe that could not tell (an older build, a company login it does not know)
    # does not void the consent; another kind it does report still asks again.
    return always_run(adapter) and (login in ("none", "unknown") or consent["login"] in ("none", "unknown"))


def consent_text(adapter, login: str) -> dict:
    """The box of design §12.3, for this vendor and kind of sign-in."""
    training = ("조직 계정의 정책이 정합니다. 내부 데이터를 묻기 전에 확인하세요." if login == "org"
                else adapter.TRAINING)
    paragraphs = [
        ["전송되는 것", "질문, 이 대화의 이전 질문과 답 요약, 관련 문서 조각, 표·열 이름, 그리고 모델이 실행한 "
                   f"조회 결과(행 데이터). 이 PC의 {adapter.PRODUCT}를 거쳐 {adapter.VENDOR}(외부)으로 전송됩니다."],
        ["누구의 계정인가", "본인이 터미널에서 직접 로그인한 계정입니다. askdb는 로그인 화면을 띄우지 않고, "
                     "계정 정보나 토큰을 읽거나 저장하지 않습니다. 사용량은 본인 계정의 한도·요금에서 차감됩니다."],
        ["학습 사용과 보관", training],
        ["askdb가 하는 일", "이 앱이 askdb의 읽기 전용 조회 도구 외에는 아무것도 쓰지 못하게 제한하고, 연결 테스트와 "
                        "매 실행에서 확인합니다. 연결 확인에 짧은 요청 한 번이 쓰입니다. 전송 이후의 처리는 askdb가 통제할 수 "
                        "없습니다. " + adapter.REDUCED],
    ]
    return {"title": "본인 계정으로, 이 PC에서만 쓰는 연결입니다", "paragraphs": paragraphs,
            "boxes": [list(box) for box in BOXES], "version": TEXT_VERSION,
            "warning": PERSONAL_WARNING if login == "plan" else
            LOGIN_WORDS["unknown"] + ". 계정의 약관과 설정을 직접 확인하세요." if login == "unknown" else None}
