"""The direct connection: an OpenAI-compatible address and an API key instead of a configured OpenCode model.

Runs go through OpenCode like every CLI backend: `run_config` gives the provider block that askdb's
per-run layer carries and the environment variables of the run. The key travels only in the
environment (`ASKDB_DIRECT_KEY`, referred to by `{env:...}` in the layer), never in a file of the run.
`preflight` is the stdlib client behind the first steps of the connection test and the model listing.
Checked against OpenCode 2.3.2 (see docs/design-direct-connection.md).
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, vault

NAME = "direct"
PROVIDER = "askdb-direct"  # OpenCode's provider id; a model is `askdb-direct/<id>`
PACKAGE = "@opencode/ai/providers/openai-compatible"  # bundled in OpenCode: nothing is downloaded
ENV_KEY = "ASKDB_DIRECT_KEY"
REF = "direct"  # the vault item
EFFORTS = ("low", "medium", "high")
FIELDS = ("base_url", "models", "model", "ca_file", "header", "allow_http", "effort")
MODEL_ID = re.compile(r"[A-Za-z0-9._:/@-]{1,200}")  # the same spelling as backends.MODEL_ID
HEADER_NAME = re.compile(r"[A-Za-z0-9-]{1,40}")
FORBIDDEN_HEADERS = {"authorization", "host", "cookie", "connection"}
FORBIDDEN_PREFIXES = ("content-", "transfer-", "proxy-")
LOOPBACK = ("localhost", "127.0.0.1", "::1")
BLOCKED_NAMES = ("metadata", "metadata.google.internal")
MAX_URL, MAX_MODELS, MAX_CA = 500, 50, 1_000_000
TIMEOUT, MAX_BODY = 15, 1_000_000

STALE = "주소가 바뀌어 API 키를 다시 입력해야 합니다."
CONSENT = "직접 연결로 데이터를 보내려면 먼저 전송 동의가 필요합니다."
NO_ADDRESS = "직접 연결의 주소가 설정되지 않았습니다."
NO_MODELS = "직접 연결에 쓸 모델 ID를 하나 이상 입력하세요."
GENERIC_DESTINATION = "질문, 관련 문서 조각과 조회 결과는 직접 연결로 지정한 주소로 전송됩니다."


class DirectError(RuntimeError):
    """Its message is meant for the user as it is."""


# --- settings ---------------------------------------------------------------------------------

def defaults() -> dict:
    return {"base_url": None, "models": [], "model": None, "ca_file": None, "header": None,
            "allow_http": False, "effort": False, "consent": None}


def address_of(host: str):
    """The IP address a host name spells, in any of the forms a resolver accepts (2852039166, 0xa9.254...)."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def blocked(address) -> bool:
    """Link-local (cloud metadata lives there) and "any" addresses are never a model server."""
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_link_local or address.is_unspecified


def check_base_url(value, allow_http: bool = False) -> str | None:
    """The address as askdb keeps it (no trailing slash); None for nothing. ValueError otherwise."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("주소는 글자여야 합니다.")
    text = value.strip()
    if not text:
        return None
    if len(text) > MAX_URL:
        raise ValueError(f"주소는 {MAX_URL}자까지입니다.")
    # OpenCode substitutes {env:..} and {file:..} in its config text: braces could read a file.
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char in "{}\\" for char in text):
        raise ValueError("주소에 공백, 제어 문자, { } \\ 는 쓸 수 없습니다.")
    try:
        parts = urllib.parse.urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("주소 형식이 잘못됐습니다. 예: https://llm.example.com/v1") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host:
        raise ValueError("주소는 https://호스트/경로 형식이어야 합니다. 예: https://llm.example.com/v1")
    if "@" in parts.netloc:
        raise ValueError("주소에 사용자 이름이나 비밀번호를 넣을 수 없습니다. 키는 API 키 칸에 입력하세요.")
    if parts.query or parts.fragment or "?" in text or "#" in text:
        raise ValueError("주소에는 ? 나 # 부분을 넣을 수 없습니다.")
    if not host.isascii():
        raise ValueError("주소의 호스트는 영문 이름이어야 합니다.")
    address = address_of(host)
    if host.rstrip(".") in BLOCKED_NAMES or address is not None and blocked(address):
        raise ValueError("이 주소는 모델 서버로 쓸 수 없습니다 (링크 로컬·메타데이터 주소).")
    if scheme == "http" and host not in LOOPBACK and not allow_http:
        raise ValueError("http 주소는 암호화되지 않습니다. 내부망이라면 '내부망 http 허용'을 켜세요.")
    shown = f"[{host}]" if ":" in host else host
    return f"{scheme}://{shown}{f':{port}' if port else ''}{parts.path.rstrip('/')}"


def host_of(base_url: str | None) -> str | None:
    """`host[:port]` of an address that `check_base_url` passed."""
    return urllib.parse.urlsplit(base_url).netloc.lower() if base_url else None


def origin_of(base_url: str) -> str:
    parts = urllib.parse.urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


def check_models(value) -> list[str]:
    if not (isinstance(value, list) and all(isinstance(item, str) for item in value)):
        raise ValueError("모델 ID는 목록이어야 합니다.")
    if not all(MODEL_ID.fullmatch(item) for item in value):
        raise ValueError("모델 ID는 영문·숫자와 . _ : / @ - 로 200자까지입니다.")
    if len(set(value)) != len(value):
        raise ValueError("같은 모델 ID가 두 번 들어 있습니다.")
    if len(value) > MAX_MODELS:
        raise ValueError(f"모델 ID는 {MAX_MODELS}개까지입니다.")
    return list(value)


def check_model(value, models: list[str]) -> str | None:
    if value is None or value == "":
        return None
    if value in models:
        return value
    raise ValueError("기본 모델은 모델 ID 목록에 있는 것이어야 합니다.")


def check_header(value) -> str | None:
    if value is None or value == "":
        return None
    low = value.lower() if isinstance(value, str) else ""
    if (isinstance(value, str) and HEADER_NAME.fullmatch(value) and low not in FORBIDDEN_HEADERS
            and not low.startswith(FORBIDDEN_PREFIXES)):
        return value
    raise ValueError("키를 보낼 헤더 이름은 영문·숫자·-로 40자까지이며 Authorization 등 예약된 이름은 쓸 수 없습니다. "
                     "비워 두면 Authorization: Bearer 로 보냅니다.")


def check_ca_file(value, exists: bool = False) -> str | None:
    """An absolute path (`~` is expanded). With `exists` the file must be a readable file of at most 1 MB."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("CA 파일 경로는 글자여야 합니다.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("CA 파일은 절대 경로로 입력하세요.")
    if exists:
        try:
            if not path.is_file() or path.stat().st_size > MAX_CA:
                raise OSError
            with open(path, "rb") as handle:
                handle.read(1)
        except OSError:
            raise ValueError("CA 파일을 읽을 수 없습니다. 1MB 이하의 .pem 파일 경로를 확인하세요.") from None
    return str(path)


def check_flag(value, what: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError(f"{what}은(는) 켜짐/꺼짐(true/false)이어야 합니다.")


def check_consent(value, base_url: str | None) -> dict | None:
    """Kept only while it names the host the address has now."""
    if (isinstance(value, dict) and isinstance(value.get("host"), str) and isinstance(value.get("at"), str)
            and base_url and value["host"] == host_of(base_url)):
        return {"host": value["host"], "at": value["at"]}
    return None


def check_settings(data, check_files: bool = False) -> dict:
    """A normalised copy of a `direct` section; ValueError with a Korean message otherwise."""
    if not isinstance(data, dict):
        raise ValueError("direct: JSON 객체여야 합니다.")
    out = defaults()
    out["allow_http"] = check_flag(data.get("allow_http", False), "내부망 http 허용")
    out["effort"] = check_flag(data.get("effort", False), "추론 강도 단계 보내기")
    out["base_url"] = check_base_url(data.get("base_url"), out["allow_http"])
    out["models"] = check_models(data.get("models", []))
    out["model"] = check_model(data.get("model"), out["models"])
    out["header"] = check_header(data.get("header"))
    out["ca_file"] = check_ca_file(data.get("ca_file"), check_files)
    out["consent"] = check_consent(data.get("consent"), out["base_url"])
    return out


def load_section(data) -> dict:
    """What a settings file says, field by field: what is wrong falls back to its default."""
    out = defaults()
    if not isinstance(data, dict):
        return out
    for name, flag in (("allow_http", "내부망 http 허용"), ("effort", "추론 강도 단계 보내기")):
        try:
            out[name] = check_flag(data.get(name, False), flag)
        except ValueError:
            pass
    for name, check in (("base_url", lambda v: check_base_url(v, out["allow_http"])), ("models", check_models),
                        ("header", check_header), ("ca_file", check_ca_file)):
        try:
            out[name] = check(data.get(name, defaults()[name]))
        except ValueError:
            pass
    try:
        out["model"] = check_model(data.get("model"), out["models"])
    except ValueError:
        pass
    out["consent"] = check_consent(data.get("consent"), out["base_url"])
    return out


def update(old: dict, changes) -> dict:
    """`old` with the fields in `changes` replaced and checked. The consent is never taken from `changes`;
    it stays only while the host is the same."""
    if not isinstance(changes, dict):
        raise ValueError("direct: JSON 객체여야 합니다.")
    merged = {**old, **{name: changes[name] for name in FIELDS if name in changes}}
    if "model" not in changes and isinstance(merged.get("models"), list) and merged.get("model") not in merged["models"]:
        merged["model"] = None  # the list no longer has it
    return check_settings(merged, check_files=bool(changes.get("ca_file")))


def default_model(section: dict) -> str | None:
    return section["model"] or (section["models"][0] if section["models"] else None)


def stale(section: dict, described: dict | None = None) -> bool:
    """A key is stored, for another address than the current one."""
    described = described or vault.describe(REF)
    return bool(described["present"] and section["base_url"]
                and described["origin"] != origin_of(section["base_url"]))


def problem(section: dict, models: bool = True) -> str | None:
    """Why the connection cannot be used yet (Korean), or None. The same order as `status_of` shows them.
    `models=False`: for reading the server's model list, which needs none entered."""
    if not section["base_url"]:
        return NO_ADDRESS
    if models and not section["models"]:
        return NO_MODELS
    if stale(section):
        return STALE
    if not (section["consent"] and section["consent"]["host"] == host_of(section["base_url"])):
        return CONSENT
    return None


def destination(section: dict) -> str:
    host = host_of(section["base_url"])
    return f"질문, 관련 문서 조각과 조회 결과는 {host} 로 전송됩니다 (직접 연결)." if host else GENERIC_DESTINATION


def stored_key(section: dict) -> str | None:
    """The key for the current address; None when there is none. DirectError when it is for another one."""
    try:
        return vault.get(REF, origin_of(section["base_url"]))
    except vault.VaultError as exc:
        raise DirectError(str(exc)) from None


def key_digest(section: dict) -> str:
    """What the proof key holds of the API key: a hash, "" without one, "stale" for another address's."""
    try:
        key = stored_key(section)
    except DirectError:
        return "stale"
    import hashlib

    return hashlib.sha256(key.encode()).hexdigest()[:16] if key else ""


def proof_extra(section: dict) -> list:
    """Added to the proof key: a new host, key, CA, header or effort setting asks for a new test."""
    return [origin_of(section["base_url"]) if section["base_url"] else "",
            urllib.parse.urlsplit(section["base_url"] or "").path, section["header"], section["ca_file"],
            section["effort"], key_digest(section) if section["base_url"] else ""]


# --- a run ------------------------------------------------------------------------------------

@dataclass
class DirectRun:
    """What one run needs besides askdb's layer: the provider block (no key in it) and the environment."""
    provider: dict = field(default_factory=dict)
    env: dict = field(default_factory=dict)


def run_config(section: dict) -> DirectRun:
    if not section["base_url"]:
        raise DirectError(NO_ADDRESS)
    if not section["models"]:
        raise DirectError(NO_MODELS)
    key = stored_key(section)
    # No time limit on an AI task unless the person set one (설정 › 답변 › 시간 제한 '직접 연결: …', milliseconds
    # here): OpenCode's own are 5 minutes for the first byte and 15 between chunks.
    from . import waits

    first, chunk = waits.get("direct_first"), waits.get("direct_chunk")
    settings = {"baseURL": section["base_url"], "headerTimeout": int(first * 1000) if first else False,
                "chunkTimeout": int(chunk * 1000) if chunk else False}
    if key:
        if section["header"]:
            settings["headers"] = {section["header"]: "{env:" + ENV_KEY + "}"}
        else:
            settings["apiKey"] = "{env:" + ENV_KEY + "}"
    variants = [{"id": name, "settings": {"reasoningEffort": name}} for name in EFFORTS] if section["effort"] else []
    provider = {"name": "askdb 직접 연결", "package": PACKAGE, "settings": settings,
                "models": {name: {"name": name, "variants": variants} for name in section["models"]}}
    env = {}
    if key:
        env[ENV_KEY] = key
    if section["ca_file"]:
        env["NODE_EXTRA_CA_CERTS"] = section["ca_file"]
    return DirectRun(provider, env)


# --- the connection pre-check -----------------------------------------------------------------

HINTS = {
    401: "API 키가 맞지 않습니다. 키를 다시 입력하거나, 키를 보내는 헤더 이름을 확인하세요.",
    403: "키는 맞지만 권한이 없습니다. 이 키로 모델을 쓸 수 있는지 관리자에게 확인하세요.",
    404: "주소나 모델 ID를 찾지 못했습니다. 주소가 …/v1 처럼 API 경로까지 들어 있는지 확인하세요.",
    429: "요청 한도를 넘었습니다. 잠시 뒤 다시 시험하세요.",
}


@dataclass
class Reply:
    status: int
    body: bytes
    location: str | None = None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is an answer to report, never a road to follow: the key must not follow it."""

    def redirect_request(self, *args, **kwargs):
        return None


def is_loopback(host: str) -> bool:
    address = address_of(host)
    return host in LOOPBACK or address is not None and address.is_loopback


def proxies_for(url: str) -> dict:
    """The proxies of the environment and the system registry, none for this machine."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if is_loopback(host):
        return {}
    return {name: value for name, value in urllib.request.getproxies().items() if name in ("http", "https")}


def check_resolved(host: str, port: int) -> None:
    """Every address the name resolves to must be usable (no link-local, no "any")."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise DirectError(f"{host} 의 주소를 찾지 못했습니다. 주소 철자와 사내 DNS·VPN 연결을 확인하세요.") from None
    for item in found:
        address = address_of(item[4][0].split("%")[0])
        if address is not None and blocked(address):
            raise DirectError(f"{host} 가 모델 서버로 쓸 수 없는 주소(링크 로컬)를 가리킵니다.")


def request(section: dict, key: str | None, method: str, suffix: str, payload: dict | None = None) -> Reply:
    """One request to the address. DirectError (Korean) when there is no HTTP answer at all."""
    url = section["base_url"] + suffix
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    proxies = proxies_for(url)
    proxied = bool(proxies.get(parts.scheme)) and not urllib.request.proxy_bypass(parts.netloc)
    if not proxied and not is_loopback(host):  # a proxy resolves the name itself
        check_resolved(host, parts.port or (443 if parts.scheme == "https" else 80))
    context = ssl.create_default_context()
    if section["ca_file"]:
        try:
            context.load_verify_locations(cafile=section["ca_file"])
        except (OSError, ssl.SSLError):
            raise DirectError("CA 파일을 읽을 수 없습니다. .pem 파일 경로와 내용을 확인하세요.") from None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies),
                                         urllib.request.HTTPSHandler(context=context), NoRedirect)
    headers = {"User-Agent": f"askdb/{__version__}", "Accept": "application/json"}
    if key:
        headers[section["header"] or "Authorization"] = key if section["header"] else f"Bearer {key}"
    data = None
    if payload is not None:
        data, headers["Content-Type"] = json.dumps(payload).encode(), "application/json"
    try:
        with opener.open(urllib.request.Request(url, data, headers, method=method), timeout=TIMEOUT) as response:
            return Reply(response.status, response.read(MAX_BODY))
    except urllib.error.HTTPError as exc:
        with exc:
            return Reply(exc.code, exc.read(MAX_BODY), exc.headers.get("Location"))
    except UnicodeEncodeError:
        raise DirectError("API 키에 HTTP 헤더로 보낼 수 없는 문자가 있습니다.") from None
    except (TimeoutError, socket.timeout):
        raise DirectError(f"{host} 에서 {TIMEOUT}초 안에 응답이 없습니다. 프록시·방화벽 설정을 확인하세요.") from None
    except urllib.error.URLError as exc:
        raise DirectError(explain_transport(exc.reason, host)) from None
    except OSError as exc:
        raise DirectError(explain_transport(exc, host)) from None
    except ValueError:  # http.client.InvalidURL and the like
        raise DirectError("주소 형식이 잘못됐습니다.") from None
    except Exception as exc:  # http.client.HTTPException: not an HTTP server, or it hung up
        raise DirectError(f"{host} 가 올바른 HTTP 응답을 하지 않았습니다 ({type(exc).__name__}).") from None


def explain_transport(reason, host: str) -> str:
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return f"{host} 에서 {TIMEOUT}초 안에 응답이 없습니다. 프록시·방화벽 설정을 확인하세요."
    if isinstance(reason, ssl.SSLCertVerificationError):
        return f"{host} 의 인증서를 확인하지 못했습니다. 조직 인증서라면 CA 파일(.pem)을 지정하세요."
    if isinstance(reason, ssl.SSLError):
        return f"{host} 와 보안 연결(TLS)을 맺지 못했습니다. https 주소와 포트가 맞는지 확인하세요."
    if isinstance(reason, socket.gaierror):
        return f"{host} 의 주소를 찾지 못했습니다. 주소 철자와 사내 DNS·VPN 연결을 확인하세요."
    if isinstance(reason, ConnectionRefusedError):
        return f"{host} 에 연결할 수 없습니다 (연결 거부). 주소와 포트를 확인하세요."
    return f"{host} 에 연결하지 못했습니다. 주소와 네트워크(프록시·VPN)를 확인하세요."


def hint_for(reply: Reply, host: str) -> str:
    if 300 <= reply.status < 400:
        where = urllib.parse.urlsplit(reply.location or "").hostname
        return (f"{host} 가 {where or '다른 경로'} 로 넘기려 합니다. 보안을 위해 따라가지 않습니다. "
                "넘겨 주는 최종 주소를 입력하세요.")
    if reply.status in HINTS:
        return HINTS[reply.status]
    if reply.status >= 500:
        return f"{host} 서버에 문제가 있습니다 (HTTP {reply.status}). 잠시 뒤 다시 시험하거나 관리자에게 문의하세요."
    return f"{host} 가 요청을 받아들이지 않았습니다 (HTTP {reply.status})."


def snippet(reply: Reply) -> str:
    """What the server said, for the details: redacted (the key included) and cut to 300 characters."""
    from .backends import redact

    text = reply.body.decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
        error = data.get("error") if isinstance(data, dict) else None
        message = error.get("message") if isinstance(error, dict) else error or (
            data.get("message") if isinstance(data, dict) else None)
        text = message if isinstance(message, str) else text
    except (ValueError, RecursionError):
        pass
    return " ".join(redact(text).split())[:300]


def detail_of(reply: Reply) -> str:
    said = snippet(reply) if reply.status >= 400 else ""
    return f"HTTP {reply.status}" + (f": {said}" if said else "")


def model_ids(reply: Reply) -> list[str] | None:
    """The ids of a `/models` answer; None when it is not a list of models."""
    try:
        data = json.loads(reply.body)
    except (ValueError, RecursionError):
        return None
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return None
    ids = [item.get("id") if isinstance(item, dict) else item for item in items]
    return list(dict.fromkeys(i for i in ids if isinstance(i, str) and MODEL_ID.fullmatch(i)))


def model_windows(reply) -> dict:
    """{id: (window, output)} of the models whose `/models` item states them (ctxwindow.from_listing)."""
    from .ctxwindow import from_listing

    try:
        data = json.loads(reply.body)
    except (ValueError, RecursionError):
        return {}
    items = data.get("data") if isinstance(data, dict) else data
    found = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and MODEL_ID.fullmatch(item["id"]):
            window, output = from_listing(item)
            if window:
                found[item["id"]] = (window, output)
    return found


def fetch_models(section: dict) -> list[str]:
    """The model ids the server lists, with the stored key. DirectError (Korean) when it cannot. A window a
    model's item states is remembered as 연결이 알려준 값 (ctxwindow)."""
    if not section["base_url"]:
        raise DirectError(NO_ADDRESS)
    host = host_of(section["base_url"])
    reply = request(section, stored_key(section), "GET", "/models")
    if reply.status in (404, 405):
        raise DirectError("이 서버는 모델 목록을 알려 주지 않습니다. 모델 ID를 직접 입력하세요.")
    ids = model_ids(reply) if reply.status == 200 else None
    if ids is None:
        raise DirectError(hint_for(reply, host) if reply.status != 200 else
                          f"{host} 의 응답이 모델 목록 형식이 아닙니다. 주소가 …/v1 처럼 API 경로까지 들어 있는지 확인하세요.")
    from .ctxwindow import record_reported

    for model, (window, output) in model_windows(reply).items():
        record_reported(NAME, model, window, output)
    return ids[:200]


def preflight(section: dict) -> list[dict]:
    """The three checks D1 (address), D2 (authentication) and D3 (models) as
    [{"state": ok|fail|skip, "detail", "hint"}, ...]. Nothing here raises."""
    steps = [{"state": "skip", "detail": "", "hint": ""} for _ in range(3)]

    def put(index: int, state: str, detail: str = "", hint: str = "") -> list[dict]:
        steps[index] = {"state": state, "detail": detail, "hint": hint}
        return steps

    host, chat = host_of(section["base_url"]), False
    try:
        key = stored_key(section)
        reply = request(section, key, "GET", "/models")
        if reply.status in (404, 405):  # no model list here: one tiny call tells the rest
            chat = True
            reply = request(section, key, "POST", "/chat/completions", {
                "model": default_model(section), "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1, "stream": False})
    except DirectError as exc:
        return put(0, "fail", "", str(exc))
    if 300 <= reply.status < 400:
        return put(0, "fail", detail_of(reply), hint_for(reply, host))
    put(0, "ok", detail_of(reply))
    if chat and reply.status in (400, 422):  # the key was accepted; the model or the body was not
        put(1, "ok", "인증을 통과했습니다.")
        return put(2, "fail", detail_of(reply), "이 서버가 모델 ID를 받아들이지 않았습니다. 모델 ID를 확인하세요.")
    listed = None if chat else model_ids(reply)
    if reply.status != 200 or not chat and listed is None:
        return put(1, "fail", detail_of(reply) if reply.status != 200 else "HTTP 200: 모델 목록 형식이 아닙니다.",
                   hint_for(reply, host) if reply.status != 200 else HINTS[404])
    put(1, "ok", "인증을 통과했습니다." if key else "키 없이 응답했습니다.")
    if chat:
        return put(2, "ok", "이 서버는 모델 목록을 알려 주지 않아 호출로 확인했습니다.")
    missing = [name for name in section["models"] if name not in listed]
    if missing:
        return put(2, "fail", f"서버 목록에 없는 모델: {', '.join(missing)}"[:300],
                   "모델 ID의 철자를 확인하거나 '목록 불러오기'로 서버가 아는 ID를 고르세요.")
    return put(2, "ok", f"모델 {len(section['models'])}개를 확인했습니다.")
