"""The direct connection (design-direct-connection §7): validation, the vault, the layer and the key's
path, the connection pre-check, the API, and questions through the fake OpenCode. Nothing leaves the machine."""
import asyncio
import base64
import contextlib
import io
import json
import os
import shutil
import ssl
import stat
import subprocess
import threading
import time
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from askdb import agent, backends, backup, cli, cli_opencode, direct, osdep, sources, vault
from askdb.config import Project
from askdb.model import sync
from conftest import gone
from test_evals import EVALS, built, case, finished, project, put, run_file, workspace  # noqa: F401 (fixtures)
from test_web import CHATS, SHOP, answered, ask, client, new_chat, post, show, until, wait_test

KEY = "sk-test-FAKE-0123456789abcd"
MODELS = ["corp-llm-a", "corp-llm-b"]
ALL = {"settings": "/api/settings", "status": "/api/status"}


# --- a fake OpenAI-compatible server on loopback ----------------------------------------------

class Llm:
    """Answers `/v1/models` and `/v1/chat/completions`; `seen` is what it was asked."""

    def __init__(self):
        self.models, self.models_status, self.chat_status = list(MODELS), 200, 200
        self.delay, self.redirect, self.echo, self.require = 0.0, None, False, "Bearer " + KEY
        self.seen, self.scheme, self.server, self.context = [], "http", None, None

    @property
    def url(self) -> str:
        return f"{self.scheme}://127.0.0.1:{self.server.server_port}/v1"

    def start(self, context=None):
        llm = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, body, headers=()):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                with contextlib.suppress(OSError):
                    self.send_response(status)
                    for name, value in headers:
                        self.send_header(name, value)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            def answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode() if length else ""
                got = self.headers.get("Authorization") or self.headers.get("X-Api-Key")
                llm.seen.append({"method": self.command, "path": self.path, "auth": got, "body": body})
                time.sleep(llm.delay)
                if llm.redirect:
                    return self.send(302, b"", [("Location", llm.redirect)])
                if llm.require and got not in (llm.require, KEY):
                    said = f"Incorrect API key provided: {got}" if llm.echo else "bad key"
                    return self.send(401, {"error": {"message": said}})
                if self.path.endswith("/models"):
                    if llm.models_status != 200:
                        return self.send(llm.models_status, {"error": {"message": "no such route"}})
                    return self.send(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in llm.models]})
                if self.path.endswith("/chat/completions"):
                    return self.send(llm.chat_status, {"choices": [{"message": {"role": "assistant", "content": "pong"}}]})
                self.send(404, {"error": {"message": "nothing here"}})

            do_GET = do_POST = answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        if context is not None:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
            self.scheme = "https"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def llm():
    server = Llm().start()
    yield server
    server.stop()


def connect(server, key=KEY, models=MODELS, consent=True, backend=True, **extra):
    """Save the direct connection as the screen would: address, key, consent."""
    changes = {"direct": {"base_url": server.url, "models": list(models), **extra}}
    if backend:
        changes["backend"] = "direct"
    backends.update_settings(changes)
    if key:
        backends.set_direct_secret(key)
    if consent:
        backends.grant_direct_consent(direct.host_of(server.url))


def section():
    return backends.load_settings()[0]["direct"]


def pick(model=None, variant=None):
    return backends.Choice("direct", model or direct.default_model(section()), "saved", variant)


def prove(model=None, **kwargs):
    return asyncio.run(backends.prove(pick(model), **kwargs))


def states(result):
    return [step["state"] for step in result["steps"]]


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    base = tmp_path_factory.mktemp("direct")
    shutil.copytree(SHOP / "data", base / "data")
    p = Project(base / "shop")
    p.init()
    sources.add(p, str(base / "data"), "shop")
    sync(p)
    return p


def ask_direct(project, history=None, model=None, variant=None, **kwargs):
    history = [] if history is None else history
    return asyncio.run(backends.ask_cli(project, "금액은?", history, pick(model, variant), **kwargs))


# --- validation -------------------------------------------------------------------------------

@pytest.mark.parametrize("given, expected", [
    ("https://llm.example.com/v1", "https://llm.example.com/v1"),
    ("  https://llm.example.com/v1/// ", "https://llm.example.com/v1"),
    ("HTTPS://LLM.Example.com:8443/api/v1/", "https://llm.example.com:8443/api/v1"),
    ("https://llm.example.com", "https://llm.example.com"),
    ("http://localhost:11434/v1", "http://localhost:11434/v1"),
    ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1"),
    ("http://[::1]:8000/v1", "http://[::1]:8000/v1"),
    ("https://[2001:db8::1]/v1", "https://[2001:db8::1]/v1"),
    ("", None), (None, None), ("   ", None),
])
def test_a_good_address(given, expected):
    assert direct.check_base_url(given) == expected


@pytest.mark.parametrize("given", [
    "llm.example.com/v1", "ftp://llm.example.com/v1", "file:///etc/passwd", "https:///v1", "https://",
    "https://user:pw@llm.example.com/v1", "https://user@llm.example.com/v1",
    "https://llm.example.com/v1?key=1", "https://llm.example.com/v1#x", "https://llm.example.com/v1?",
    "https://llm.example.com/{file:~/.ssh/id_rsa}", "https://llm.example.com/{env:HOME}", "https://{x}.example.com",
    "https://llm.example.com/a b", "https://llm.example.com/a\nb", "https://llm.example.com/a\x00b",
    "https://llm.example.com\\@evil.example.com/v1",
    "https://169.254.169.254/v1", "http://169.254.169.254/latest", "https://169.254.1.1/v1",
    "https://[fe80::1]/v1", "https://[::ffff:169.254.169.254]/v1", "https://0.0.0.0/v1", "https://[::]/v1",
    "https://2852039166/v1", "https://0xa9.0xfe.0xa9.0xfe/v1", "https://metadata/v1",
    "https://metadata.google.internal/computeMetadata", "https://metadata.google.internal./x",
    "http://llm.example.com/v1",  # plain http needs the switch
    "https://llm.example.com:99999/v1", "https://한글.example.com/v1", "https://llm.example.com/" + "a" * 500,
    5, ["https://x.example.com"],
])
def test_a_bad_address_is_refused(given):
    with pytest.raises(ValueError, match="[가-힣]"):
        direct.check_base_url(given)


def test_http_is_allowed_for_the_internal_network_when_asked():
    assert direct.check_base_url("http://llm.corp.example:8080/v1", allow_http=True) == "http://llm.corp.example:8080/v1"
    with pytest.raises(ValueError):
        direct.check_base_url("http://169.254.169.254/v1", allow_http=True)  # blocked whatever the switch


def test_models_header_ca_and_flags(tmp_path):
    assert direct.check_models(["a", "b/c:d@e"]) == ["a", "b/c:d@e"]
    for bad in ("a", ["a", "a"], ["a b"], [1], ["{env:X}"], [f"m{n}" for n in range(51)], ["x" * 201]):
        with pytest.raises(ValueError):
            direct.check_models(bad)
    assert direct.check_model("a", ["a"]) == "a" and direct.check_model("", ["a"]) is None
    with pytest.raises(ValueError):
        direct.check_model("b", ["a"])
    assert direct.check_header("X-Api-Key") == "X-Api-Key" and direct.check_header("") is None
    for bad in ("Authorization", "authorization", "Host", "Cookie", "Content-Type", "Transfer-Encoding",
                "Connection", "Proxy-Authorization", "X Key", "X_Key", "a" * 41, 3, "{env:X}"):
        with pytest.raises(ValueError):
            direct.check_header(bad)
    pem = tmp_path / "ca.pem"
    pem.write_text("x", encoding="utf-8")
    assert direct.check_ca_file(str(pem), exists=True) == str(pem) and direct.check_ca_file(None) is None
    for bad in ("relative.pem", str(tmp_path), str(tmp_path / "missing.pem"), 3):
        with pytest.raises(ValueError):
            direct.check_ca_file(bad, exists=True)
    big = tmp_path / "big.pem"
    big.write_bytes(b"x" * 1_000_001)
    with pytest.raises(ValueError):
        direct.check_ca_file(str(big), exists=True)
    assert direct.check_ca_file(str(tmp_path / "missing.pem")) == str(tmp_path / "missing.pem")  # no look when loading
    for bad in ("yes", 1, None):
        with pytest.raises(ValueError):
            direct.check_flag(bad, "x")


def test_the_section_loads_tolerantly(llm):
    path = backends.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"backend": "direct", "opencode": {"model": "corp/llm-a"}, "direct": {
        "base_url": "https://169.254.169.254/v1", "models": ["a", "a"], "model": "zzz", "header": "Authorization",
        "ca_file": "relative", "allow_http": "yes", "effort": True,
        "consent": {"host": "elsewhere", "at": "x"}}}), encoding="utf-8")
    settings, error = backends.load_settings()
    assert error is None and settings["backend"] == "direct" and settings["opencode"] == {"model": "corp/llm-a"}
    assert settings["direct"] == {**direct.defaults(), "effort": True}
    for damaged in ("x", ["a"], 5, {"base_url": 7}):
        path.write_text(json.dumps({"backend": "direct", "direct": damaged}), encoding="utf-8")
        settings, error = backends.load_settings()
        assert error is None and settings["direct"] == direct.defaults() and settings["backend"] == "direct"
    path.write_text(json.dumps({"backend": "direct"}), encoding="utf-8")
    assert backends.load_settings()[0]["direct"] == direct.defaults()


def test_saving_checks_the_section_and_a_new_host_clears_the_consent(llm):
    connect(llm)
    assert section()["consent"]["host"] == direct.host_of(llm.url)
    backends.update_settings({"direct": {"effort": True}})  # same host: the consent stays
    assert section()["consent"] and section()["effort"] is True
    backends.update_settings({"direct": {"base_url": llm.url.replace("127.0.0.1", "localhost")}})
    assert section()["consent"] is None
    for bad in ({"base_url": "https://{x}"}, {"models": "a"}, {"header": "Host"}, {"ca_file": "/no/such.pem"},
                {"model": "zzz"}, {"effort": "yes"}):
        with pytest.raises(ValueError, match="[가-힣]"):
            backends.update_settings({"direct": bad})
    backends.update_settings({"direct": {"consent": {"host": "x", "at": "y"}}})  # not a field to set
    assert section()["consent"] is None
    with pytest.raises(ValueError):
        backends.grant_direct_consent("someone.example.com")
    backends.update_settings({"direct": {"models": ["x"], "model": "x"}})
    backends.update_settings({"direct": {"models": ["y"]}})  # the default is not in the new list: dropped
    assert section()["model"] is None and section()["models"] == ["y"]
    assert backends.choose(backends.load_settings()[0]) == backends.Choice("direct", "y", "saved")


# --- the vault --------------------------------------------------------------------------------

def test_the_vault_file_and_its_origin_binding():
    vault.put("direct", "bearer", "https://llm.example.com", KEY)
    path = vault.path()
    assert path == backends.settings_path().parent / "vault.json"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    data = json.loads(path.read_text(encoding="utf-8"))
    item = data["items"]["direct"]
    assert data["version"] == 1 and (item["kind"], item["origin"], item["use"], item["value"]) == (
        "bearer", "https://llm.example.com", "llm", KEY) and item["created_at"]
    assert vault.get("direct", "https://llm.example.com") == KEY
    with pytest.raises(vault.VaultError, match="주소가 바뀌어"):
        vault.get("direct", "https://other.example.com")
    assert vault.get("none", "https://llm.example.com") is None
    shown = vault.describe("direct")
    assert shown == {"present": True, "last4": KEY[-4:], "origin": "https://llm.example.com"} and KEY not in str(shown)
    vault.put("direct", "bearer", "https://llm.example.com", "short-key")
    assert vault.describe("direct")["last4"] is None  # too short to show a part of
    for bad in ("", "a\nb", "a\rb", "a\x00b", "x" * 8001, 5, None):
        with pytest.raises(ValueError):
            vault.put("direct", "bearer", "https://llm.example.com", bad)
    assert vault.get("direct", "https://llm.example.com") == "short-key"  # a refused value changed nothing
    vault.drop("direct")
    assert vault.describe("direct") == {"present": False, "last4": None, "origin": None}
    path.write_text("{ damaged", encoding="utf-8")
    assert vault.get("direct", "https://llm.example.com") is None


def test_scrub_hides_the_value_in_every_form():
    vault.put("direct", "bearer", "https://llm.example.com", "k/e+y=value&more 12345")
    value = "k/e+y=value&more 12345"
    forms = [value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value),
             base64.b64encode(value.encode()).decode(), base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")]
    for form in forms:
        assert vault.scrub(f"before {form} after") == "before <redacted> after"
        assert form not in backends.redact(f"error: {form}")
    assert vault.scrub("nothing here") == "nothing here" and vault.scrub("") == ""


def test_redact_covers_the_key_wherever_the_text_comes_from(llm):
    connect(llm)
    run = backends.Run(error=f"upstream said: key {KEY} refused", stderr=f"x\nhttps://h.example/{KEY}\n")
    assert KEY not in str(backends.no_answer(run, "직접 연결"))
    assert KEY not in backends.last_lines(f"a\n{KEY}\nb", 5)
    assert KEY not in backends.redact(f"{KEY[:10]}{KEY[10:]} and {urllib.parse.quote(KEY)}")


# --- the layer, the environment and the proof key ---------------------------------------------

LEGACY_LAYER = {"mcp": {"servers": {"askdb": {"type": "local", "command": ["<mcp>"], "disabled": False}}},
                "permissions": [{"action": "*", "resource": "*", "effect": "deny"},
                                {"action": "askdb_run_sql", "resource": "*", "effect": "allow"},
                                {"action": "askdb_report", "resource": "*", "effect": "allow"},
                                *({"action": f"askdb_{name}", "resource": "*", "effect": "allow"}
                                  for name in ("read_web", "read_many", "find_pages", "site_search", "sitemap"))],
                "policies": [{"action": "provider.use", "resource": "opencode", "effect": "deny"}],
                "share": "disabled", "update": "disable"}
# 0.8.3: the file's size and time left the key (the same on every start); 0.8.5: the tools that find pages.
LEGACY_KEYS = {None: "b83ccf735230cc80146576bccbb17951ea733447cc9351b5471443f90eb200cb",
               "corp/llm-a": "2648a68f2ab42958dd40d1436beb5385e4b3ff96f3888632953f9273a3539cb7"}


def test_the_opencode_layer_and_its_proof_key_are_pinned(monkeypatch):
    """The layer and key of the `opencode` backend. Changed on purpose by `read_web` (design-live-web §7) and
    again by the tools that find pages (§14): the connection test is asked again after such an update; it must not
    change otherwise."""
    assert cli_opencode.layer(["<mcp>"], []) == LEGACY_LAYER
    assert "providers" not in cli_opencode.layer(["<mcp>"], ["x"])
    monkeypatch.setattr(backends, "present", lambda path: True)
    det = {"path": "/x/opencode", "version": "2.3.2"}
    for model, key in LEGACY_KEYS.items():
        assert backends.proof_key(cli_opencode, det, model) == key
        assert backends.proof_key(cli_opencode, det, model) != backends.proof_key(cli_opencode, det, model, ["x"])


def test_the_direct_provider_block(llm, tmp_path):
    connect(llm, header=None, effort=True)
    via = direct.run_config(section())
    assert via.provider == {
        "name": "askdb 직접 연결", "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": llm.url, "apiKey": "{env:ASKDB_DIRECT_KEY}", "headerTimeout": False, "chunkTimeout": False},
        "models": {name: {"name": name, "variants": [{"id": v, "settings": {"reasoningEffort": v}}
                                                     for v in ("low", "medium", "high")]} for name in MODELS}}
    assert via.env == {"ASKDB_DIRECT_KEY": KEY} and KEY not in json.dumps(via.provider)
    run_dir = tmp_path / "run"
    (run_dir / "work").mkdir(parents=True)
    backends.write_layer(cli_opencode, run_dir, tmp_path, [], via)
    for file in (run_dir / "opencode.json", run_dir / "work" / "opencode.json"):
        text = file.read_text(encoding="utf-8")
        assert KEY not in text and "{env:ASKDB_DIRECT_KEY}" in text
        assert json.loads(text)["providers"]["askdb-direct"] == via.provider
        assert json.loads(text)["policies"] == LEGACY_LAYER["policies"]
    backends.write_layer(cli_opencode, run_dir, tmp_path, [])  # the other backends: no provider at all
    assert "providers" not in json.loads((run_dir / "opencode.json").read_text(encoding="utf-8"))


def test_another_header_no_key_and_a_ca_file(llm, tmp_path):
    pem = tmp_path / "ca.pem"
    pem.write_text("x", encoding="utf-8")
    connect(llm, header="X-Api-Key", ca_file=str(pem))
    via = direct.run_config(section())
    assert via.provider["settings"] == {"baseURL": llm.url, "headerTimeout": False, "chunkTimeout": False, "headers": {"X-Api-Key": "{env:ASKDB_DIRECT_KEY}"}}
    assert all(m["variants"] == [] for m in via.provider["models"].values())
    assert via.env == {"ASKDB_DIRECT_KEY": KEY, "NODE_EXTRA_CA_CERTS": str(pem)}
    backends.clear_direct_secret()
    bare = direct.run_config(section())
    assert bare.provider["settings"] == {"baseURL": llm.url, "headerTimeout": False, "chunkTimeout": False} and "ASKDB_DIRECT_KEY" not in bare.env
    assert bare.env == {"NODE_EXTRA_CA_CERTS": str(pem)}


def test_run_model_prefixes_the_provider(llm):
    connect(llm)
    assert backends.run_model(pick("corp-llm-a")) == "askdb-direct/corp-llm-a"
    assert backends.run_model(pick("corp-llm-a", "high")) == "askdb-direct/corp-llm-a#high"
    assert backends.run_model(backends.Choice("direct", None, "saved"), "corp-llm-b") == "askdb-direct/corp-llm-b"
    with pytest.raises(backends.BackendError):
        backends.run_model(backends.Choice("direct", None, "saved"))


def test_the_proof_key_follows_host_key_ca_header_and_effort(llm, fake_cli, tmp_path):
    connect(llm)
    first = backends.key_of(pick())
    assert first == backends.key_of(pick())
    assert backends.key_of(pick("corp-llm-b")) != first
    backends.set_direct_secret(KEY + "-new")
    assert backends.key_of(pick()) != first
    backends.set_direct_secret(KEY)
    assert backends.key_of(pick()) == first
    seen = {first}
    for change in ({"effort": True}, {"header": "X-Api-Key"}, {"base_url": llm.url + "/x"}):
        backends.update_settings({"direct": change})
        backends.set_direct_secret(KEY)  # the origin is the same; a path change keeps the key
        seen.add(backends.key_of(pick()))
        assert len(seen) == len(set(seen))
    assert len(seen) == 4
    assert KEY not in "".join(seen)
    pem = tmp_path / "ca.pem"
    pem.write_text("x", encoding="utf-8")
    backends.update_settings({"direct": {"ca_file": str(pem)}})
    assert backends.key_of(pick()) not in seen


# --- the pre-check ----------------------------------------------------------------------------

def pre(server, **extra):
    connect(server, backend=False, **extra)
    return direct.preflight(section())


def test_a_good_server_passes_d1_to_d3(llm):
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["ok", "ok", "ok"], steps
    assert [(r["method"], r["path"]) for r in llm.seen] == [("GET", "/v1/models")]
    assert llm.seen[0]["auth"] == "Bearer " + KEY
    assert direct.fetch_models(section()) == MODELS


def test_another_header_carries_the_key_without_bearer(llm):
    llm.require = KEY
    assert [s["state"] for s in pre(llm, header="X-Api-Key")] == ["ok", "ok", "ok"]
    assert llm.seen[-1]["auth"] == KEY


@pytest.mark.parametrize("status, hint", [
    (401, direct.HINTS[401]), (403, direct.HINTS[403]), (429, direct.HINTS[429]),
])
def test_refusals_are_explained(llm, status, hint):
    llm.models_status, llm.require = status, None
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["ok", "fail", "skip"] and steps[1]["hint"] == hint
    assert KEY not in json.dumps(steps)


def test_a_wrong_key_is_401(llm):
    llm.require = "Bearer another"
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["ok", "fail", "skip"] and steps[1]["hint"] == direct.HINTS[401]


def test_no_model_list_falls_back_to_one_chat_call(llm):
    llm.models_status = 404
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["ok", "ok", "ok"], steps
    assert [(r["method"], r["path"]) for r in llm.seen] == [("GET", "/v1/models"), ("POST", "/v1/chat/completions")]
    assert json.loads(llm.seen[1]["body"]) == {"model": "corp-llm-a", "messages": [{"role": "user", "content": "ping"}],
                                                "max_tokens": 1, "stream": False}
    llm.chat_status = 404
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["ok", "fail", "skip"] and steps[1]["hint"] == direct.HINTS[404]
    llm.chat_status = 422
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["ok", "ok", "fail"]
    with pytest.raises(direct.DirectError, match="모델 목록을 알려 주지 않습니다"):
        direct.fetch_models(section())


def test_a_listed_model_that_is_missing_fails_d3(llm):
    llm.models = ["corp-llm-a"]
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["ok", "ok", "fail"] and "corp-llm-b" in steps[2]["detail"]


def test_a_redirect_is_never_followed(llm):
    other = Llm().start()
    try:
        llm.redirect = other.url + "/models"
        steps = pre(llm)
        assert [s["state"] for s in steps] == ["fail", "skip", "skip"] and "따라가지 않습니다" in steps[0]["hint"]
        assert other.seen == [] and "/v1/models" not in steps[0]["hint"]  # the Location's host only
        with pytest.raises(direct.DirectError):
            direct.fetch_models(section())
    finally:
        other.stop()


def test_a_slow_server_times_out(llm, monkeypatch):
    monkeypatch.setattr(direct, "TIMEOUT", 0.3)
    llm.delay = 1.5
    steps = pre(llm)
    assert [s["state"] for s in steps] == ["fail", "skip", "skip"]
    assert "안에 응답이 없습니다" in steps[0]["hint"] and "프록시" in steps[0]["hint"]


def test_nothing_listening_and_a_name_that_does_not_exist(llm, monkeypatch):
    backends.update_settings({"direct": {"base_url": "http://127.0.0.1:9/v1", "models": ["m"]}})
    backends.set_direct_secret(KEY)
    steps = direct.preflight(section())
    assert steps[0]["state"] == "fail" and "연결할 수 없습니다" in steps[0]["hint"]
    def unknown(*args, **kwargs):
        raise direct.socket.gaierror(8, "nodename nor servname provided")

    monkeypatch.setattr(direct.socket, "getaddrinfo", unknown)  # no real lookup
    backends.update_settings({"direct": {"base_url": "https://nope.example.com/v1"}})
    backends.set_direct_secret(KEY)
    steps = direct.preflight(section())
    assert steps[0]["state"] == "fail" and "주소를 찾지 못했습니다" in steps[0]["hint"]


def test_a_name_that_resolves_to_a_link_local_address_is_refused(monkeypatch):
    monkeypatch.setattr(direct.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("169.254.169.254", 443))])
    backends.update_settings({"direct": {"base_url": "https://llm.example.com/v1", "models": ["m"]}})
    steps = direct.preflight(section())
    assert steps[0]["state"] == "fail" and "링크 로컬" in steps[0]["hint"]


def test_environment_proxies_are_used_and_loopback_bypasses_them(llm, monkeypatch):
    proxy = Llm().start()
    try:
        proxy.require = None
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server.server_port}")
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.server.server_port}")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        assert [s["state"] for s in pre(llm)] == ["ok", "ok", "ok"] and proxy.seen == []  # loopback goes direct
        backends.update_settings({"direct": {"base_url": "http://llm.corp.example:8080/v1", "allow_http": True}})
        backends.set_direct_secret(KEY)
        monkeypatch.setattr(direct.urllib.request, "proxy_bypass", lambda host: False)
        assert direct.preflight(section())[0]["state"] in ("ok", "fail")
        assert [r["path"] for r in proxy.seen][:1] == ["http://llm.corp.example:8080/v1/models"]  # via the proxy
    finally:
        proxy.stop()


def test_the_upstream_body_is_redacted_and_cut(llm):
    llm.echo, llm.require = True, "Bearer another"
    steps = pre(llm)
    assert steps[1]["state"] == "fail" and KEY not in json.dumps(steps, ensure_ascii=False)
    assert "<redacted>" in steps[1]["detail"] or "key" in steps[1]["detail"]
    text = direct.snippet(direct.Reply(500, ("x " * 400 + KEY).encode()))
    assert len(text) <= 300 and KEY not in text


@pytest.fixture
def tls(tmp_path):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is not installed")
    config = tmp_path / "ssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=localhost\n"
                      "[ext]\nsubjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=CA:TRUE\n", encoding="utf-8")
    pem, key = tmp_path / "ca.pem", tmp_path / "ca.key"
    done = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out",
                           str(pem), "-days", "2", "-config", str(config)], capture_output=True)
    if done.returncode:
        pytest.skip("openssl cannot make a certificate here")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(pem), str(key))
    server = Llm().start(context)
    yield server, pem
    server.stop()


def test_a_self_signed_server_needs_its_ca_file(tls):
    server, pem = tls
    steps = pre(server)
    assert [s["state"] for s in steps] == ["fail", "skip", "skip"] and "인증서를 확인하지 못했습니다" in steps[0]["hint"]
    assert "CA 파일" in steps[0]["hint"]
    assert [s["state"] for s in pre(server, ca_file=str(pem))] == ["ok", "ok", "ok"]
    broken = pem.parent / "broken.pem"
    broken.write_text("not a certificate", encoding="utf-8")
    steps = pre(server, ca_file=str(broken))
    assert steps[0]["state"] == "fail" and "CA 파일을 읽을 수 없습니다" in steps[0]["hint"]


def test_plain_http_to_a_tls_port_is_explained(tls):
    server, _ = tls
    backends.update_settings({"direct": {"base_url": server.url.replace("https", "http"), "models": ["m"]}})
    backends.set_direct_secret(KEY)
    steps = direct.preflight(section())
    assert steps[0]["state"] == "fail" and steps[0]["hint"]


# --- the connection test, status and the catalog ----------------------------------------------

def test_the_test_refuses_without_consent_and_sends_nothing(llm, fake_cli):
    connect(llm, consent=False)
    with pytest.raises(backends.BackendError, match="먼저 전송 동의가 필요합니다"):
        prove()
    assert llm.seen == [] and fake_cli.calls() == []
    state = backends.current()[2]
    assert not state["ready"] and state["reason"] == direct.CONSENT


def test_status_follows_the_design_order(llm, fake_cli, monkeypatch):
    def reason():
        return backends.current()[2]["reason"]

    backends.update_settings({"backend": "direct"})
    assert reason() == direct.NO_ADDRESS
    backends.update_settings({"direct": {"base_url": llm.url}})
    assert reason() == direct.NO_MODELS
    backends.update_settings({"direct": {"models": MODELS}})
    assert reason() == direct.CONSENT  # no key at all is allowed
    backends.grant_direct_consent(direct.host_of(llm.url))
    assert reason() is None  # 0.8.3: usable without a test
    backends.set_direct_secret(KEY)
    assert reason() is None
    other = Llm().start()
    try:
        backends.update_settings({"direct": {"base_url": other.url}})  # the key belongs to the old address
        assert reason() == direct.STALE
        assert asyncio.run(backends.overview())["backends"][2]["direct"]["secret"] == {
            "present": True, "last4": KEY[-4:], "stale": True}
        backends.set_direct_secret(KEY)
        assert reason() == direct.CONSENT  # a new host asks again
    finally:
        other.stop()
    monkeypatch.setattr(backends, "which", lambda name: None)
    backends.update_settings({"backend": "opencode"})
    assert backends.status(backends.load_settings()[0])["backend"] == "opencode"


def test_the_whole_test_passes_in_seven_steps(llm, fake_cli):
    connect(llm)
    seen = []
    result = prove(on_step=seen.append)
    assert result["ok"] and states(result) == ["ok"] * 7, result["steps"]
    assert [s["code"] for s in result["steps"]] == ["D1", "D2", "D3", "P1", "P2", "P3", "P4"]
    assert [s["label"] for s in result["steps"][:3]] == ["주소 연결", "인증", "모델 확인"]
    assert seen[-1] == result["steps"] and any(s[0]["state"] == "run" for s in seen)
    [proof] = backends.load_settings()[0]["proofs"]
    assert proof["ok"] and proof["key"] == result["key"] == backends.key_of(pick())
    assert backends.current()[2]["ready"] is True
    [run] = fake_cli.runs()
    assert run["argv"][-2:] == ["--model", "askdb-direct/corp-llm-a"]
    assert run["key_set"] is True and run["direct"]["settings"] == {"baseURL": llm.url,
                                                                    "apiKey": "{env:ASKDB_DIRECT_KEY}", "headerTimeout": False, "chunkTimeout": False}
    assert KEY not in fake_cli.log.read_text(encoding="utf-8") and KEY not in json.dumps(result)
    assert "NODE_EXTRA_CA_CERTS" not in json.dumps(run) and run["ca"] is None
    # opencode stays what it was: no provider, no variable
    assert all("direct" not in c for c in fake_cli.calls() if c.get("argv") in (["--version"],))


def test_the_layer_file_in_the_run_folder_never_holds_the_key(llm, fake_cli):
    connect(llm)
    texts = []
    real = backends.write_layer

    def spy(adapter, run_dir, root, others, via=None):
        real(adapter, run_dir, root, others, via)
        for file in (run_dir / "opencode.json", run_dir / "work" / "opencode.json"):
            texts.append(file.read_text(encoding="utf-8"))
        assert not any(KEY in path.read_text(encoding="utf-8", errors="replace")
                       for path in run_dir.rglob("*") if path.is_file())

    fake_cli.monkeypatch.setattr(backends, "write_layer", spy)
    assert prove()["ok"]
    assert texts and all(KEY not in text and "providers" in text for text in texts)
    assert all(c["key_set"] for c in fake_cli.calls() if "direct" in c)


def test_a_failing_address_stops_before_the_model_is_asked(llm, fake_cli):
    connect(llm)
    llm.require = "Bearer other"
    result = prove()
    assert not result["ok"] and states(result) == ["ok", "fail", "skip", "skip", "skip", "skip", "skip"]
    assert fake_cli.runs() == []  # nothing was sent to the model
    [proof] = backends.load_settings()[0]["proofs"]
    assert proof["ok"] is False and proof["failed"] == ["D2"]
    assert backends.current()[2]["warning"].startswith("연결 확인에 실패했습니다")


def test_text_mode_through_the_direct_connection(llm, fake_cli, shop):
    connect(llm)
    fake_cli.mode("text-only")
    result = prove()
    assert result["ok"], result["steps"]
    assert result["steps"][5]["detail"] == backends.TEXT_MODE_OK
    answer = ask_direct(shop)
    assert answer.result["rows"] and answer.backend == f"직접 연결 ({direct.host_of(llm.url)})"
    assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "askdb-direct/corp-llm-a"]


def test_a_question_in_tool_mode(llm, fake_cli, shop):
    connect(llm, model="corp-llm-b")
    assert prove()["ok"]
    history, live = [], []
    answer = ask_direct(shop, history, on_query=live.append)
    assert live == answer.queries == ["SELECT 1"] and answer.result["rows"]
    host = direct.host_of(llm.url)
    assert (answer.backend, answer.model) == (f"직접 연결 ({host})", "corp-llm-b")
    run = fake_cli.runs()[-1]
    assert run["argv"][-2:] == ["--model", "askdb-direct/corp-llm-b"] and run["key_set"]
    assert run["files"] == ["opencode.json"] and KEY not in fake_cli.log.read_text(encoding="utf-8")
    assert len(history) == 2


def test_the_level_is_sent_only_when_the_provider_declares_it(llm, fake_cli, shop):
    connect(llm, effort=True)
    assert prove()["ok"]
    ask_direct(shop, variant="high")
    assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "askdb-direct/corp-llm-a#high"]
    backends.update_settings({"direct": {"effort": False}})
    backends.set_direct_secret(KEY)
    assert prove()["ok"]
    with pytest.raises(backends.BackendError, match="Variant unavailable"):
        ask_direct(shop, variant="high")


def test_a_question_without_a_key_or_with_a_stale_key_does_not_start(llm, fake_cli, shop):
    connect(llm)
    assert prove()["ok"]
    backends.update_settings({"direct": {"base_url": llm.url + "/other"}})  # same origin: the key stays
    assert direct.run_config(section()).env == {"ASKDB_DIRECT_KEY": KEY}
    backends.update_settings({"direct": {"base_url": llm.url.replace("127.0.0.1", "localhost")}})
    with pytest.raises(backends.BackendError, match="주소가 바뀌어"):
        ask_direct(shop)
    assert direct.problem(section()) == direct.STALE


def test_the_catalog_is_built_from_the_settings_without_a_process(llm, fake_cli):
    connect(llm, effort=True, model="corp-llm-b")
    cat = asyncio.run(backends.catalog())
    assert cat["supported"] and cat["backend"] == "direct" and cat["variants_known"] is True
    assert [(m["id"], m["tools"], m["variants"], m["proven"]) for m in cat["models"]] == [
        ("corp-llm-a", None, ["low", "medium", "high"], False), ("corp-llm-b", None, ["low", "medium", "high"], False)]
    assert cat["default"] == {"id": "corp-llm-b", "resolved": "corp-llm-b", "proven": False}
    assert not [c for c in fake_cli.calls() if c["argv"][:1] == ["api"]]
    assert backends.check_choice("corp-llm-a", "high", cat) is None
    assert backends.check_choice("nope", None, cat) and backends.check_choice(None, "extreme", cat)
    backends.update_settings({"direct": {"effort": False}})
    cat = asyncio.run(backends.catalog())
    assert all(m["variants"] is None for m in cat["models"])
    assert backends.check_choice("corp-llm-a", "high", cat) == backends.NO_EFFORT
    assert backends.cached_catalog()["models"][0]["id"] == "corp-llm-a"


def test_settings_command_and_doctor_never_print_the_key(llm, fake_cli, capsys, monkeypatch):
    connect(llm)
    cli.settings_command("direct", "corp-llm-b")
    out = capsys.readouterr().out
    assert direct.host_of(llm.url) in out and "직접 연결" in out and KEY not in out and section()["model"] == "corp-llm-b"
    monkeypatch.setattr(cli.sys, "argv", ["askdb", "settings", "--backend", "direct"])
    cli.main(["settings", "--backend", "direct"])
    assert KEY not in capsys.readouterr().out
    result = prove()
    text = asyncio.run(backends.report(result))
    assert KEY not in text and "## 직접 연결" in text and "D1 주소 연결: 통과" in text and "API 키: 저장됨" in text
    assert "X-Api" not in text


def test_mcp_drops_the_key_from_its_environment(tmp_path, monkeypatch):
    p = Project(tmp_path / "p")
    p.init()
    seen = {}
    monkeypatch.setenv("ASKDB_DIRECT_KEY", KEY)
    from askdb import mcp_server

    monkeypatch.setattr(mcp_server, "serve", lambda project, trace, *more: seen.update(env=os.environ.get("ASKDB_DIRECT_KEY", "gone")))
    cli.main(["mcp", str(p.root)])
    assert seen == {"env": "gone"} and "ASKDB_DIRECT_KEY" not in os.environ


# --- the API ----------------------------------------------------------------------------------

def put_direct(c, **data):
    return post(c, "/api/settings/direct", data, "PUT")


def everything(replies):
    return json.dumps([getattr(r, "text", r) for r in replies])


def test_the_api_flow_never_returns_the_key(workspace, llm, fake_cli, project, monkeypatch):
    replies = []
    with client(workspace) as c:
        shown = c.get("/api/settings")
        replies.append(shown)
        entry = shown.json()["backends"][2]
        assert (entry["id"], entry["label"], entry["external"], entry["found"], entry["supported"]) == (
            "direct", "직접 연결", True, True, True)
        assert entry["direct"] == {"base_url": None, "host": None, "models": [], "model": None, "ca_file": None,
                                   "header": None, "allow_http": False, "effort": False, "consent": None,
                                   "secret": {"present": False, "last4": None, "stale": False}}
        assert shown.json()["settings"]["direct"] == direct.defaults()
        for bad in ({"base_url": "https://{x}"}, {"models": ["a b"]}, {"header": "Host"}, {"ca_file": "x"}):
            reply = put_direct(c, **bad)
            assert reply.status_code == 400 and reply.json()["error"], bad
        reply = put_direct(c, base_url=llm.url, models=MODELS, model="corp-llm-a", effort=True)
        replies.append(reply)
        assert reply.status_code == 200, reply.text
        entry = reply.json()["backends"][2]
        host = direct.host_of(llm.url)
        assert entry["direct"]["host"] == host and entry["direct"]["models"] == MODELS and entry["models"] == MODELS
        assert entry["destination"] == f"질문, 관련 문서 조각과 조회 결과는 {host} 로 전송됩니다 (직접 연결)."
        assert reply.json()["settings"]["direct"]["consent"] is None

        assert post(c, "/api/settings/direct/secret", {"secret": "a\nb"}, "PUT").status_code == 400
        assert post(c, "/api/settings/direct/secret", {}, "PUT").status_code == 400
        reply = post(c, "/api/settings/direct/secret", {"secret": KEY}, "PUT")
        replies.append(reply)
        assert reply.json()["backends"][2]["direct"]["secret"] == {"present": True, "last4": KEY[-4:], "stale": False}
        assert post(c, "/api/settings/direct/consent", {"host": "elsewhere.example.com"}).status_code == 409
        assert post(c, "/api/settings/direct/consent", {}).status_code == 409
        replies.append(post(c, "/api/settings/direct/consent", {"host": host}))
        assert replies[-1].json()["settings"]["direct"]["consent"]["host"] == host

        reply = post(c, "/api/settings/direct/models")
        replies.append(reply)
        assert reply.json() == {"models": MODELS}
        assert section()["models"] == MODELS  # reading the list saves nothing
        llm.models = ["corp-llm-a", "corp-llm-b", "corp-llm-c"]
        assert post(c, "/api/settings/direct/models").json()["models"][-1] == "corp-llm-c"
        llm.require = "Bearer other"
        failed = post(c, "/api/settings/direct/models")
        replies.append(failed)
        assert failed.status_code == 400 and failed.json()["error"] == direct.HINTS[401]
        llm.require = "Bearer " + KEY

        assert put_direct(c, **{}).status_code == 200
        picked = post(c, "/api/settings", {"backend": "direct"}, "PUT")
        replies.append(picked)
        assert picked.json()["choice"] == {"backend": "direct", "source": "saved"}
        status = c.get("/api/status")
        replies.append(status)
        ai = status.json()["ai"]
        assert (ai["backend"], ai["label"], ai["model"], ai["ready"], ai["reason"]) == (
            "direct", f"직접 연결 ({host})", "corp-llm-a", True, None)
        assert ai["destination"].startswith(f"질문, 관련 문서 조각과 조회 결과는 {host} 로")

        assert post(c, "/api/settings/test").status_code == 202
        found = wait_test(c)
        replies.append(c.get("/api/settings/test"))
        assert found["result"]["ok"], found
        assert [s["code"] for s in found["steps"]] == ["D1", "D2", "D3", "P1", "P2", "P3", "P4"]
        assert "D1 주소 연결: 통과" in found["report"]

        monkeypatch.setenv("FAKE_DELAY", "1")
        cid = new_chat(c)
        assert ask(c, cid, "금액은?").status_code == 202
        for blocked in (post(c, "/api/settings/direct/consent", {"host": host}), put_direct(c, effort=False),
                        post(c, "/api/settings/direct/secret", {"secret": "x" * 20}, "PUT"),
                        post(c, "/api/settings/direct/secret", {}, "DELETE")):
            assert blocked.status_code == 409 and blocked.json()["code"] == "busy", blocked.text  # while answering
        entry = answered(c, cid)["entries"][-1]
        replies.append(c.get(f"{CHATS}/{cid}"))
        assert entry["error"] is None and entry["backend"] == f"직접 연결 ({host})" and entry["model"] == "corp-llm-a"
        assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "askdb-direct/corp-llm-a"]

        # the host changes: the key and the consent are gone from use, the screen is told
        other = Llm().start()
        try:
            reply = put_direct(c, base_url=other.url)
            replies.append(reply)
            direct_view = reply.json()["backends"][2]["direct"]
            assert direct_view["consent"] is None and direct_view["secret"]["stale"] is True
            assert reply.json()["backends"][2]["proof"] is None
            ai = c.get("/api/status").json()["ai"]
            assert ai["ready"] is False and ai["reason"] == direct.STALE
            assert ask(c, new_chat(c), "?").status_code == 409
        finally:
            other.stop()
        deleted = post(c, "/api/settings/direct/secret", {}, "DELETE")
        replies.append(deleted)
        assert deleted.json()["backends"][2]["direct"]["secret"] == {"present": False, "last4": None, "stale": False}
        assert vault.describe("direct")["present"] is False
        assert c.put("/api/settings/direct", json={}).status_code == 403  # the guard covers the new routes
        assert c.post("/api/settings/direct/models").status_code == 403
    assert KEY not in everything(replies)
    for file in backends.settings_path().parent.rglob("*"):   # sessions/ (kept sessions) is a folder
        if file.is_file() and file.name != "vault.json":
            assert KEY not in file.read_text(encoding="utf-8", errors="replace"), file
    with open(backends.settings_path(), encoding="utf-8") as handle:
        assert KEY not in handle.read()
    assert not list(project.chats.glob("*")) or all(KEY not in f.read_text(encoding="utf-8", errors="replace")
                                                    for f in project.chats.rglob("*") if f.is_file())


def test_a_backup_holds_no_key_and_settings_hold_none_either(workspace, llm, project, fake_cli):
    connect(llm)
    assert prove()["ok"]
    path = backup.create(project, "manual", {})
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            assert KEY.encode() not in archive.read(name), name
    for folder in (project.root, workspace, backends.settings_path().parent):
        for file in folder.rglob("*"):
            if file.is_file() and file.name != "vault.json":
                assert KEY.encode() not in file.read_bytes(), file
    assert KEY in vault.path().read_text(encoding="utf-8")  # the one place


def test_an_answer_and_its_trace_never_hold_the_key(workspace, llm, project, fake_cli):
    connect(llm)
    with client(workspace) as c:
        assert post(c, "/api/settings/test").status_code == 202
        assert wait_test(c)["result"]["ok"]
        cid = new_chat(c)
        assert ask(c, cid, "금액은?").status_code == 202
        entry = answered(c, cid)["entries"][-1]
        assert entry["error"] is None and KEY not in json.dumps(entry)
        assert KEY not in c.get(f"{CHATS}/{cid}/export.md").text


def test_a_stop_during_a_question_kills_the_group_and_clears_the_connection(workspace, llm, fake_cli, project):
    connect(llm)
    with client(workspace) as c:
        assert post(c, "/api/settings/test").status_code == 202
        assert wait_test(c)["result"]["ok"]
        fake_cli.mode("hang")
        cid = new_chat(c)
        assert ask(c, cid, "느린 질문").status_code == 202
        until(fake_cli.pids, "the fake CLI")
        assert post(c, f"{CHATS}/{cid}/cancel").json() == {"cancelled": True}
        assert answered(c, cid)["entries"][-1]["error"] == "중지했습니다."
        assert all(gone(pid) for pid in fake_cli.pids())
        fake_cli.mode("ok")
        assert put_direct(c, effort=True).status_code == 200  # nothing is left running


def test_two_questions_at_once(workspace, llm, fake_cli, project, monkeypatch):
    connect(llm)
    with client(workspace) as c:
        assert post(c, "/api/settings/test").status_code == 202
        assert wait_test(c)["result"]["ok"]
        monkeypatch.setenv("FAKE_DELAY", "1")
        cids = [new_chat(c) for _ in range(2)]
        for number, cid in enumerate(cids):
            assert ask(c, cid, f"동시 질문 {number}").status_code == 202
        assert len(c.get(CHATS).json()["running"]) == 2
        for number, cid in enumerate(cids):
            [entry] = answered(c, cid)["entries"]
            assert (entry["error"], entry["question"]) == (None, f"동시 질문 {number}"), entry
            assert entry["result"]["rows"] and entry["backend"].startswith("직접 연결 (")
        runs = [r for r in fake_cli.runs() if r["prompt"] and "동시 질문" in r["prompt"]]
        assert len(runs) == 2 and all(r["key_set"] and r["argv"][-2:] == ["--model", "askdb-direct/corp-llm-a"]
                                      for r in runs)
        assert len({r["config"] for r in runs}) == 2  # each question has its own run folder


def test_an_evaluation_uses_the_default_model(workspace, llm, fake_cli, project):
    connect(llm, model="corp-llm-b")
    with client(workspace) as c:
        assert post(c, "/api/settings/test", {"model": "corp-llm-b"}).status_code == 202
        assert wait_test(c)["result"]["ok"]
        assert put(c, [case(1, "text", must_include=["확인 했"])]).status_code == 200
        rid = post(c, f"{EVALS}/runs").json()["id"]
        finished(c)
        run = run_file(c, rid)
        assert (run["backend"], run["model"], run["mode"], run["cancelled"]) == (
            f"직접 연결 ({direct.host_of(llm.url)})", "corp-llm-b", "tool", False)
        assert [r["error"] for r in run["cases"]] == [None]
        assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "askdb-direct/corp-llm-b"]


def test_a_conversation_picks_among_the_configured_models_and_levels(workspace, llm, fake_cli, project):
    connect(llm, effort=True)
    with client(workspace) as c:
        assert post(c, "/api/settings/test").status_code == 202
        assert wait_test(c)["result"]["ok"]
        models = c.get("/api/models").json()
        assert [m["id"] for m in models["models"]] == MODELS and models["models"][0]["variants"] == [
            "low", "medium", "high"]
        cid = new_chat(c)
        headers = {"Origin": "http://127.0.0.1:8765"}
        assert c.patch(f"{CHATS}/{cid}", json={"model": "nope"}, headers=headers).status_code == 400
        assert c.patch(f"{CHATS}/{cid}", json={"model": "corp-llm-b", "effort": "high"}, headers=headers).status_code == 200
        assert ask(c, cid, "금액은?").status_code == 202  # 0.8.3: an untested model is asked at once
        assert answered(c, cid)["entries"][-1]["error"] is None
        assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "askdb-direct/corp-llm-b#high"]
