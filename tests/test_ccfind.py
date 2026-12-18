"""0.8.4: Claude Code found by asking the person's shells (fixed argument lists, a fake runner here), saved
by itself; and the company environment (address and credential variables) used after an informed consent
bound to the variable names and the destination, values never read, kept or shown."""
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from askdb import apps, backends, cli_claude, cli_codex, shellfind
from test_apps import FAKES, YES, claude, codex, install, shop  # noqa: F401  (fixtures)

WIN = {"SystemRoot": r"C:\Windows", "PATH": r"C:\Windows\System32", "ProgramFiles": r"C:\Program Files"}
CANARY = "sk-ant-CANARY-0123456789abcdef"


class Shells:
    """A fake process layer: method key -> Reply; records every argument list it was given."""

    def __init__(self, replies: dict, windows=True):
        self.replies, self.calls, self.windows = replies, [], windows

    def run(self, argv, timeout, cwd, env):
        self.calls.append(list(argv))
        for method in shellfind.methods(self.windows, WIN if self.windows else {"SHELL": "/bin/zsh"}):
            if method.argv == list(argv):
                reply = self.replies.get(method.key)
                return reply if reply is not None else shellfind.Reply(code=1)
        raise AssertionError(f"unexpected command {argv}")


def find(replies, check, windows=True, env=None):
    shells = Shells(replies, windows)
    report = shellfind.discover(windows=windows, env=env or WIN, home=r"C:\Users\김철수", check=check,
                                run=shells.run, exists=lambda path: True)
    return report, shells


def accept(*good):
    return lambda path: (path in good, "" if path in good else "파일이 없습니다.", path)


def out(text: str, encoding="utf-8") -> shellfind.Reply:
    return shellfind.Reply(code=0, out=text.encode(encoding))


# --- the methods, with a fake process layer ---------------------------------------------------------

def test_where_exe_with_spaces_and_a_korean_user_name_in_the_console_code_page(monkeypatch):
    monkeypatch.setattr(shellfind, "code_pages", lambda windows: ["cp949"])  # a Korean Windows: OEM and ANSI 949
    path = r"C:\Users\김철수\AppData\Roaming\npm\claude.cmd"
    report, shells = find({"where": out("C:\\Users\\김철수\\AppData\\Roaming\\npm\\claude.cmd\r\n", "cp949")},
                          accept(path))
    assert report.found == {"method": "where", "label": "where.exe 로 찾음", "path": path}
    assert shells.calls[0] == ["claude", "--version"] and shells.calls[1] == [r"C:\Windows\System32\where.exe", "claude"]


@pytest.mark.parametrize("pages", [["cp437", "cp1252", "cp949"], ["cp949", "cp437"], ["cp1252", "oem", "cp949"]])
def test_a_single_byte_page_never_wins_over_the_korean_one(pages, monkeypatch):
    """cp437 (an English OEM page) decodes any bytes, so it is tried after the multi-byte pages that refuse
    what is not theirs: the Korean name is read as Korean whatever order Windows reports the pages in."""
    monkeypatch.setattr(shellfind, "code_pages", lambda windows: pages)
    name = r"C:\Users\김철수\AppData\Roaming\npm\claude.cmd"
    assert shellfind.decode((name + "\r\n").encode("cp949"), True) == name + "\r\n"
    assert shellfind.decode("C:\\Users\\Zoë\r\n".encode("cp1252"), True).startswith("C:\\Users\\Zo")  # never fails


def test_oem_and_mbcs_come_after_known_multi_byte_pages():
    """On an English Windows "oem" is cp437 (single-byte): it must never be tried before cp949."""
    order = sorted(["cp1252", "oem", "mbcs", "cp949", "cp437"], key=shellfind._rank)
    assert order == ["cp949", "oem", "mbcs", "cp1252", "cp437"]


def test_the_code_pages_are_codec_names():
    """UTF-8 is tried first on its own, so it is not listed again; on Windows every page is a codec Python has."""
    for windows in (True, False):
        pages = shellfind.code_pages(windows)
        assert all(isinstance(p, str) and p and p.lower() not in ("utf-8", "utf8", "cp65001") for p in pages)
        for page in pages if os.name == "nt" else ():
            assert b"abc".decode(page) == "abc"


def test_a_path_with_spaces_from_cmd():
    path = r"C:\Program Files\Claude Code\claude.exe"
    report, _ = find({"cmd": out(f"{path}\r\n")}, accept(path))
    assert report.found["method"] == "cmd" and report.found["path"] == path


def test_an_alias_in_the_powershell_profile_is_followed_to_its_program():
    path = r"D:\tools\claude\claude.exe"
    banner = "Loading personal and system profiles took 812ms.\r\n"
    report, shells = find({"powershell_profile": out(banner + f"PATH|Alias|{path}\r\n")}, accept(path))
    assert report.found == {"method": "powershell_profile_alias", "label": "PowerShell 프로필 별칭에서 찾음", "path": path}
    plain = next(c for c in shells.calls if "-NoProfile" in c)
    profile = shells.calls[-1]
    assert "-NoProfile" not in profile and profile[:1] == plain[:1] and profile[-1] == shellfind.PS_SCRIPT


def test_a_function_in_the_profile_gives_the_paths_it_names():
    body = 'param() & "$env:APPDATA\\npm\\claude.cmd" @args'
    path = r"C:\Users\김철수\AppData\Roaming\npm\claude.cmd"
    report, _ = find({"powershell_profile": out(f"FUNC|Function|{body}\r\n")}, accept(path),
                     env={**WIN, "APPDATA": r"C:\Users\김철수\AppData\Roaming"})
    assert report.found["method"] == "powershell_profile_function" and report.found["path"] == path


def test_a_function_that_names_no_file_is_said():
    report, _ = find({"powershell_profile": out("FUNC|Function|npx @anthropic-ai/claude-code @args\r\n")}, accept())
    assert report.found is None
    assert "다른 명령" in next(m for m in report.methods if m["key"] == "powershell_profile")["result"]


def test_the_profile_is_not_loaded_when_the_plain_shell_named_something():
    report, shells = find({"powershell": out(r"PATH|Application|C:\x\claude.exe" + "\r\n")}, accept())
    plain = next(c for c in shells.calls if c[-1] == shellfind.PS_SCRIPT and "-NoProfile" in c)
    # Windows PowerShell with the profile is not started (PowerShell 7, when this PC has it, is asked on its own:
    # its plain run names nothing here, so its profile may be loaded)
    assert report.found is None and not any(c[0] == plain[0] and "-NoProfile" not in c for c in shells.calls)
    assert "powershell_profile" not in [m["key"] for m in report.methods]


def test_a_store_alias_and_the_desktop_app_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(backends, "windows_lookup", lambda: True)
    alias = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\claude.exe"
    assert backends.check_candidate(cli_claude, alias)[1].startswith("Microsoft Store")
    desktop = tmp_path / "AnthropicClaude" / "claude.exe"
    desktop.parent.mkdir()
    desktop.write_text("x")
    ok, why, _ = backends.check_candidate(cli_claude, str(desktop))
    assert not ok and "데스크톱 앱" in why


def test_hostile_output_is_only_read_as_text():
    lines = ("INFO: Could not find files\r\nC:\\x\\claude.exe & calc.exe\r\n\"C:\\y\\claude.exe\" | evil\r\n"
             "PATH|Application|C:\\z\\claude.exe & del *\r\n%COMSPEC% /c calc\r\n")
    seen = []
    report, shells = find({m: out(lines) for m in ("where", "cmd", "powershell", "powershell_profile")},
                          lambda path: (seen.append(path), (False, "파일이 없습니다.", None))[1])
    assert report.found is None
    assert all(p.startswith(("C:\\x", "C:\\y", "C:\\z")) for p in seen)  # never "%COMSPEC%", never the INFO line
    fixed = [m.argv for m in shellfind.methods(True, WIN)]
    assert all(call in fixed for call in shells.calls)  # nothing printed ever became part of a command


def test_timeouts_huge_output_and_programs_that_are_not_there():
    huge = shellfind.Reply(code=None, out=b"x" * shellfind.MAX_OUT, truncated=True)
    report, _ = find({"direct": shellfind.Reply(error="FileNotFoundError"),
                      "where": shellfind.Reply(timed_out=True), "cmd": huge}, accept())
    results = {m["key"]: m["result"] for m in report.methods}
    assert "PATH" in results["direct"] and "8초" in results["where"] and "앞부분만" in results["cmd"]
    assert report.found is None and report.summary.startswith(shellfind.NOTHING_WIN)
    for method in shellfind.methods(True, WIN):  # the exact commands are listed
        assert method.key not in results or shellfind.shown(method.argv, True) in report.summary


def test_another_programs_version_is_not_taken():
    report, _ = find({"direct": out("claude 1.0.0 (Some Other Tool)\n")}, accept())
    assert "Claude Code가 아닌" in report.methods[0]["result"] and report.found is None


def test_unix_login_shell_and_alias():
    shells = Shells({"shell": out("Last login: today\nalias claude='/opt/cc/bin/claude --flag'\n")}, windows=False)
    zsh = shellfind.methods(False, {"SHELL": "/bin/zsh"})
    if len(zsh) < 2:
        pytest.skip("no /bin/zsh here")
    report = shellfind.discover(windows=False, env={"SHELL": "/bin/zsh", "PATH": "/nonexistent"}, home="/home/x",
                                check=accept("/opt/cc/bin/claude"), run=shells.run)
    assert report.found == {"method": "shell_alias", "label": "로그인 셸 별칭에서 찾음", "path": "/opt/cc/bin/claude"}
    assert shells.calls[-1] == ["/bin/zsh", "-i", "-l", "-c", "command -v claude"]


def test_a_shell_that_is_not_a_known_one_is_not_asked():
    assert [m.key for m in shellfind.methods(False, {"SHELL": "/tmp/evil"})] == ["direct"]


def test_run_capped_stops_at_the_limit_and_the_time():
    big = shellfind.run_capped([sys.executable, "-c", "import sys; sys.stdout.write('y' * 500000)"], 10, cap=1000)
    assert big.truncated and len(big.out) == 1000
    slow = shellfind.run_capped([sys.executable, "-c", "import time; time.sleep(30)"], 0.5)
    assert slow.timed_out and slow.code is None


def test_discovery_never_passes_user_text_to_a_shell(monkeypatch, tmp_path):
    """Whatever is in the settings, the environment or the output, every command is one of the fixed lists,
    and no subprocess is started with shell=True."""
    started = []
    real = subprocess.Popen

    def spy(argv, *args, **kwargs):
        assert not kwargs.get("shell"), argv
        started.append(list(argv))
        return real([sys.executable, "-c", "print('C:\\\\a & b')"], *args, **{**kwargs, "cwd": None})

    monkeypatch.setattr(subprocess, "Popen", spy)
    hostile = {**WIN, "PATH": "C:\\x & calc;C:\\y", "SHELL": "/bin/sh -c evil", "APPDATA": "C:\\\" & calc"}
    for windows in (True, False):
        shellfind.discover(windows=windows, env=hostile, home="/h", check=accept(), exists=lambda p: True)
    fixed = [m.argv for w in (True, False) for m in shellfind.methods(w, hostile)]
    assert started and all(call in fixed for call in started)
    assert not any("calc" in part or "evil" in part for call in started for part in call)


# --- saved by itself, and said on the screen ---------------------------------------------------

def test_what_passes_is_saved_with_how_it_was_found(claude, monkeypatch):  # noqa: F811
    monkeypatch.delenv(backends.variable_of(cli_claude))
    real = str(claude.path)
    monkeypatch.setattr(shellfind, "discover", lambda **kw: shellfind.Report(
        methods=[{"key": "powershell_profile", "label": "x", "command": "c", "result": "찾았습니다.", "candidates": []}],
        found={"method": "powershell_profile_alias", "label": "PowerShell 프로필 별칭에서 찾음",
               "path": kw["check"](real)[2]}))
    backends._discovery.clear()
    backends.start_discovery(cli_claude, wait=10)
    section = backends.load_settings()[0][cli_claude.NAME]
    assert section["bin"] == real and section["found"]["method"] == "powershell_profile_alias"
    entry = asyncio.run(backends.overview())["backends"]
    mine = next(e for e in entry if e["id"] == cli_claude.NAME)
    assert mine["found"] and mine["found_by"]["label"] == "PowerShell 프로필 별칭에서 찾음"
    # at most once a minute
    calls = []
    monkeypatch.setattr(shellfind, "discover", lambda **kw: calls.append(1))
    backends.start_discovery(cli_claude, wait=1)
    assert calls == []


def test_a_saved_path_that_is_gone_is_found_again_and_said(claude, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.delenv(backends.variable_of(cli_claude))
    settings = backends.load_settings()[0]
    settings[cli_claude.NAME]["bin"] = str(tmp_path / "gone" / "claude")
    backends.save_settings(settings)
    monkeypatch.setattr(shellfind, "discover", lambda **kw: shellfind.Report(
        found={"method": "where", "label": "where.exe 로 찾음", "path": str(claude.path)}))
    backends._discovery.clear()
    backends.ensure_found(cli_claude)
    section = backends.load_settings()[0][cli_claude.NAME]
    assert section["bin"] == str(claude.path) and section["found"]["replaced"].endswith("claude")
    assert backends.detect(cli_claude)["found"]


def test_a_candidate_that_prints_another_version_is_refused(tmp_path, monkeypatch):
    other = tmp_path / "claude"
    other.write_text('#!/bin/sh\necho "9.9.9 (Other Tool)"\n')
    if os.name == "nt":  # a file without .exe/.cmd is never started on Windows, whatever it holds
        ok, why, _ = backends.check_candidate(cli_claude, str(other))
        assert not ok and "claude.exe" in why
        return
    other.chmod(0o755)
    ok, why, _ = backends.check_candidate(cli_claude, str(other))
    assert not ok and "Claude Code" in why


@pytest.mark.parametrize("answer, passes", [("9.9.9 (Other Tool)", False), ("", False), ("2.1.345 (Claude Code)", True)])
def test_a_windows_candidate_passes_only_when_its_version_says_claude_code(answer, passes, tmp_path, monkeypatch):
    """The Windows branch (.exe started as an argument list), on any OS: only `--version` is faked."""
    monkeypatch.setattr(backends, "windows_lookup", lambda: True)
    asked = []
    monkeypatch.setattr(backends, "version_output", lambda adapter, exe: (asked.append(str(exe)), answer)[1])
    exe = tmp_path / "김철수 tools" / "claude.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    ok, why, saved = backends.check_candidate(cli_claude, str(exe))
    assert ok is passes and asked == [str(Path(os.path.abspath(exe)))]
    assert (saved == str(exe)) if passes else (saved is None and "Claude Code" in why)


def test_no_discovery_when_the_variable_names_the_file_or_the_rules_refuse(claude, monkeypatch):  # noqa: F811
    called = []
    monkeypatch.setattr(shellfind, "discover", lambda **kw: called.append(1))
    backends._discovery.clear()
    backends.ensure_found(cli_claude)
    monkeypatch.delenv(backends.variable_of(cli_claude))
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", CANARY)  # no consent to the environment: nothing starts
    backends.ensure_found(cli_claude)
    assert called == []


# --- the company environment ---------------------------------------------------------------------

def card(name):
    return next(e for e in asyncio.run(backends.overview(refresh=True))["backends"] if e["id"] == name)["env"]


def agree(name):
    env = card(name)
    backends.set_env_consent(name, env["names"], env["origins"])


def test_origin_strips_user_path_and_query():
    assert apps.origin_of("https://me:pw@GW.corp.example:8443/v1/x?key=abc#f") == "https://gw.corp.example:8443"
    assert apps.origin_of("ftp://x") is None and apps.origin_of("not a url") is None
    assert apps.loopback("http://127.0.0.1:4000") and not apps.loopback("http://gw.corp")


def test_the_card_names_variables_never_values(claude, monkeypatch, shop):  # noqa: F811
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://user:{CANARY}@gw.corp.example:8080/v1?token={CANARY}")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", CANARY)
    env = card(cli_claude.NAME)
    assert env["names"] == ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"] and env["origins"] == ["http://gw.corp.example:8080"]
    assert any("요금" in w for w in env["warnings"]) and any("암호화되지 않은" in w for w in env["warnings"])
    assert not env["consented"] and CANARY not in json.dumps(env)
    with pytest.raises(backends.BackendError, match="이 환경 그대로 사용"):
        claude.ready()
    assert claude.calls() == []  # not even --version before the consent


def test_loopback_has_no_unencrypted_warning(claude, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://localhost:4000")
    assert card(cli_claude.NAME)["warnings"] == []


def test_consent_bound_to_names_and_origin_passes_the_environment_unchanged(claude, monkeypatch, shop):  # noqa: F811
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.corp.example/v1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", CANARY)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", CANARY + "2")  # a CLAUDE_CODE_* name, scrubbed before 0.8.4
    claude.mode("api-key-source")  # the run reports a key from the environment: recorded, not refused
    agree(cli_claude.NAME)
    result = claude.ready()
    assert result["env"] == {"names": ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"],
                             "origins": ["https://gw.corp.example"]}
    proof = backends.load_settings()[0]["proofs"][-1]
    assert proof["env"]["origins"] == ["https://gw.corp.example"] and proof["key_source"] == "ANTHROPIC_API_KEY"
    claude.ask(shop)
    passed = claude.runs()[-1]["passed"]
    assert passed["ANTHROPIC_AUTH_TOKEN"] == hashlib.sha256(CANARY.encode()).hexdigest()
    assert passed["CLAUDE_CODE_OAUTH_TOKEN"] == hashlib.sha256((CANARY + "2").encode()).hexdigest()
    assert passed["ANTHROPIC_BASE_URL"] == hashlib.sha256(b"https://gw.corp.example/v1").hexdigest()
    # the values are nowhere askdb writes or answers
    doctor = asyncio.run(backends.report(result))
    texts = [backends.settings_path().read_text(encoding="utf-8"), json.dumps(asyncio.run(backends.overview())),
             json.dumps(result, ensure_ascii=False), doctor]
    texts += [p.read_text(encoding="utf-8", errors="replace") for p in backends.settings_path().parent.rglob("*")
              if p.is_file()]
    assert not any(CANARY in text for text in texts)


def test_a_changed_origin_or_name_set_asks_again_and_withdrawing_works(claude, monkeypatch, shop):  # noqa: F811
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.corp.example")
    agree(cli_claude.NAME)
    claude.ready()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://other.example")
    backends.forget()
    with pytest.raises(backends.BackendError):
        claude.ask(shop)
    assert "전송 주소" in card(cli_claude.NAME)["problem"]
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.corp.example")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CANARY)
    assert "ANTHROPIC_API_KEY" in card(cli_claude.NAME)["problem"]
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert card(cli_claude.NAME)["consented"]
    backends.set_env_consent(cli_claude.NAME, None, None, revoke=True)
    assert backends.load_settings()[0][cli_claude.NAME]["env"] is None and not card(cli_claude.NAME)["consented"]
    with pytest.raises(ValueError, match="달라졌습니다"):
        backends.set_env_consent(cli_claude.NAME, ["ANTHROPIC_BASE_URL"], ["https://other.example"])


def test_without_the_environment_a_key_in_the_run_is_said(claude, shop):  # noqa: F811
    """0.8.10.2: the test judges as a question's run does: a key the run reports (set in the person's own settings:
    askdb's own environment never passes one on) is said in the 근거, not failed."""
    claude.mode("api-key-source")
    backends.update_settings({"backend": claude.name})
    claude.consent()
    result = claude.prove()
    assert result["ok"] and "인증 방식: ANTHROPIC_API_KEY" in result["steps"][3]["detail"]


def test_codex_equivalent(codex, monkeypatch, shop):  # noqa: F811
    monkeypatch.setenv("OPENAI_BASE_URL", "https://llm.corp.example:9443/openai")
    monkeypatch.setenv("OPENAI_API_KEY", CANARY)
    env = card(cli_codex.NAME)
    assert env["names"] == ["OPENAI_API_KEY", "OPENAI_BASE_URL"] and env["origins"] == ["https://llm.corp.example:9443"]
    agree(cli_codex.NAME)
    codex.ready()
    codex.ask(shop)
    assert "OPENAI_API_KEY" in codex.runs()[-1]["passed"]
    assert CANARY not in backends.settings_path().read_text(encoding="utf-8")
