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
         ("company", "회사 데이터를 이 계정으로 보내도 되는지 확인했습니다."),
         ("training", "학습 사용 설정을 확인했습니다."))
LOGIN_WORDS = {"plan": "개인 요금제 계정", "org": "조직 계정", "api_key": "API 키 로그인", "cloud": "클라우드 계정",
               "none": "로그인 안 됨", "unknown": "로그인 종류를 알 수 없음"}
PERSONAL_WARNING = "개인 요금제 계정입니다. 회사 데이터 전송이 허용되는지 확인하세요."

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


def refusal(adapter) -> str | None:
    """Why nothing of this app may be started, not even its `--version`."""
    if reason := unavailable():
        return reason
    if name := injected(adapter):
        return INJECTED.format(name=name)
    if not osdep.has_display() or os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return NO_DESKTOP
    if osdep.volume_kind(Path(adapter.home())) == "remote":
        return NETWORK_HOME
    managed = getattr(adapter, "managed_problem", None)
    return managed() if managed else None


# --- settings ---------------------------------------------------------------------------------

def defaults() -> dict:
    return {"model": None, "effort": None, "consent": None, "bin": None}


def check_bin(value) -> str | None:
    """The executable the person named: an absolute path (checked further when it is set)."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value) <= 1000 and not re.search(r"[\x00-\x1f]", value) and os.path.isabs(value):
        return value
    raise ValueError("실행 파일 경로는 전체 경로(예: C:\\Users\\…\\claude.exe)여야 합니다.")


def check_model(value) -> str | None:
    if value is None or value == "":
        return None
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
    return {"model": check_model(data.get("model")), "effort": check_effort(adapter, data.get("effort")),
            "consent": check_consent(data.get("consent")), "bin": check_bin(data.get("bin"))}


def load_section(adapter, data) -> dict:
    """Like `check_section`, but a damaged field means its default."""
    out, data = defaults(), data if isinstance(data, dict) else {}
    with contextlib.suppress(ValueError):
        out["model"] = check_model(data.get("model"))
    with contextlib.suppress(ValueError):
        out["effort"] = check_effort(adapter, data.get("effort"))
    out["consent"] = check_consent(data.get("consent"))
    with contextlib.suppress(ValueError):
        out["bin"] = check_bin(data.get("bin"))
    return out


def new_consent(adapter, login: str) -> dict:
    return {"backend": adapter.NAME, "login": login, "at": dt.datetime.now().isoformat(timespec="seconds"),
            "version": TEXT_VERSION}


def consented(adapter, section: dict, login: str) -> bool:
    consent = section.get("consent")
    return bool(consent and consent["backend"] == adapter.NAME and consent["login"] == login
                and consent["version"] == TEXT_VERSION)


def consent_text(adapter, login: str) -> dict:
    """The box of design §12.3, for this vendor and kind of sign-in."""
    training = ("조직 계정의 정책이 정합니다. 회사 데이터를 묻기 전에 확인하세요." if login == "org"
                else adapter.TRAINING)
    paragraphs = [
        ["전송되는 것", "질문, 이 대화의 이전 질문과 답 요약, 관련 문서 조각, 표·열 이름, 그리고 모델이 실행한 "
                   f"조회 결과(행 데이터). 이 PC의 {adapter.PRODUCT}를 거쳐 {adapter.VENDOR}(외부)으로 전송됩니다."],
        ["누구의 계정인가", "본인이 터미널에서 직접 로그인한 계정입니다. askdb는 로그인 화면을 띄우지 않고, "
                     "계정 정보나 토큰을 읽거나 저장하지 않습니다. 사용량은 본인 계정의 한도·요금에서 차감됩니다."],
        ["학습 사용과 보관", training],
        ["askdb가 하는 일", "이 앱이 askdb의 읽기 전용 조회 도구 외에는 아무것도 쓰지 못하게 제한하고, 연결 테스트와 "
                        "매 실행에서 확인합니다. 전송 이후의 처리는 askdb가 통제할 수 없습니다. " + adapter.REDUCED],
    ]
    return {"title": "본인 계정으로, 이 PC에서만 쓰는 연결입니다", "paragraphs": paragraphs,
            "boxes": [list(box) for box in BOXES], "version": TEXT_VERSION,
            "warning": PERSONAL_WARNING if login == "plan" else
            LOGIN_WORDS["unknown"] + ". 계정의 약관과 설정을 직접 확인하세요." if login == "unknown" else None}
