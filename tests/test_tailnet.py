"""Tailscale on this PC, only looked at (askdb/tailnet.py): `tailscale status --json` read for what it says, a
fallback to an adapter of the Tailscale range, and what askdb never does (start, log in, change anything)."""
from __future__ import annotations

import json

import pytest

from askdb import netaddr, tailnet

RUNNING = {
    "BackendState": "Running",
    "Self": {"DNSName": "pc.tail1234.ts.net.", "TailscaleIPs": ["fd7a:115c:a1e0::1", "100.101.12.7"], "HostName": "PC"},
    "CurrentTailnet": {"Name": "owner@example.com", "MagicDNSSuffix": "tail1234.ts.net", "MagicDNSEnabled": True},
}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(tailnet, "_cache", None)


def test_running_gives_the_ipv4_the_name_without_its_dot_and_the_tailnet():
    got = tailnet.parse_status(json.dumps(RUNNING))
    assert got["state"] == "running" and got["ip"] == "100.101.12.7"
    assert got["name"] == "pc.tail1234.ts.net" and got["tailnet"] == "owner@example.com"
    assert tailnet.usable(got) and tailnet.host_of(got) == "pc.tail1234.ts.net"
    assert tailnet.host_of(got, "ip") == "100.101.12.7"
    assert "암호화" in got["note"] and "Funnel·ACL은 askdb가 건드리지 않습니다" in got["note"]
    assert got["who"] == "열 수 있는 사람: 내 tailnet(같은 Tailscale 네트워크)에 로그인된 기기"


def test_the_tailnet_name_falls_back_to_the_magicdns_suffix_and_a_bad_name_is_dropped():
    data = json.loads(json.dumps(RUNNING))
    del data["CurrentTailnet"]["Name"]
    assert tailnet.parse_status(json.dumps(data))["tailnet"] == "tail1234.ts.net"
    for bad in ("", "has space.ts.net", "../x", "10.0.0.5", None, 5):
        data["Self"]["DNSName"] = bad
        got = tailnet.parse_status(json.dumps(data))
        assert got["state"] == "running" and got["name"] is None and tailnet.host_of(got) == "100.101.12.7", bad


def test_only_an_address_of_the_tailscale_range_counts():
    data = json.loads(json.dumps(RUNNING))
    data["Self"]["TailscaleIPs"] = ["10.1.2.3", "fd7a:115c:a1e0::1"]
    assert tailnet.parse_status(json.dumps(data))["state"] == "no_address"
    data["Self"]["TailscaleIPs"] = ["100.127.255.255"]
    assert tailnet.parse_status(json.dumps(data))["ip"] == "100.127.255.255"
    data["Self"]["TailscaleIPs"] = ["100.128.0.1"]
    assert tailnet.parse_status(json.dumps(data))["state"] == "no_address"


@pytest.mark.parametrize("backend,state,words", [
    ("Stopped", "stopped", "Tailscale이 꺼져 있습니다. 작업 표시줄(메뉴 막대)의 Tailscale에서 Connect를 누르세요."),
    ("NeedsLogin", "needs_login", "Tailscale에 로그인되어 있지 않습니다. Tailscale 앱에서 직접 로그인하세요."),
    ("NeedsMachineAuth", "needs_login", "승인"),
    ("Starting", "no_address", "연결하는 중"),
    ("NoState", "no_address", "준비되지 않았습니다"),
])
def test_the_states_and_what_the_person_does_next(backend, state, words):
    got = tailnet.parse_status(json.dumps({"BackendState": backend, "CurrentTailnet": None}))
    assert got["state"] == state and words in got["message"] and not tailnet.usable(got)
    assert got["next_step"] or state == "no_address"
    assert got["ip"] is None


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", "5", '{"BackendState": 5}', '{"Self": 3}', None, "{" * 5000])
def test_garbage_says_it_could_not_read_and_never_raises(text):
    got = tailnet.parse_status(text)
    assert got["state"] == "no_address" and "읽지 못했습니다" in got["message"] and not tailnet.usable(got)


def test_without_the_program_the_message_is_the_installation_one_and_nothing_is_run(monkeypatch):
    ran = []
    monkeypatch.setattr(tailnet.shutil, "which", lambda name: None)
    monkeypatch.setattr(tailnet.os.path, "isfile", lambda path: False)
    monkeypatch.setattr(tailnet.subprocess, "run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: [])
    got = tailnet.status(fresh=True)
    assert got["state"] == "missing" and got["message"] == "이 PC에 Tailscale이 없습니다. Tailscale을 직접 설치하고 로그인한 뒤 다시 보세요."
    assert ran == []


def test_without_the_program_an_adapter_of_the_range_gives_the_address_but_not_the_name(monkeypatch):
    monkeypatch.setattr(tailnet, "program", lambda: None)
    table = netaddr.classify([{"ip": "100.101.12.7", "name": "Tailscale", "description": "Tailscale Tunnel", "up": True, "gateway": False},
                              {"ip": "192.168.0.23", "name": "Wi-Fi", "up": True, "gateway": True}])
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: table)
    got = tailnet.status(fresh=True)
    assert got["state"] == "unknown_cli" and got["ip"] == "100.101.12.7" and got["name"] is None
    assert tailnet.usable(got) and tailnet.host_of(got) == "100.101.12.7"


def test_the_one_command_is_status_json_and_nothing_else(monkeypatch):
    calls = []

    class Done:
        stdout = json.dumps(RUNNING).encode()
        returncode = 0

    monkeypatch.setattr(tailnet, "program", lambda: "/usr/bin/tailscale")
    monkeypatch.setattr(tailnet.subprocess, "run", lambda args, **k: calls.append((args, k)) or Done())
    assert tailnet.status(fresh=True)["state"] == "running"
    assert tailnet.status()["state"] == "running" and len(calls) == 1, "kept for a few seconds"
    args, options = calls[0]
    assert args == ["/usr/bin/tailscale", "status", "--json"] and options["timeout"] == 5
    assert not {"up", "down", "set", "login", "logout", "funnel", "serve", "install", "switch"} & set(args)


def test_the_program_that_fails_to_start_falls_back_to_the_adapter_or_says_stopped(monkeypatch):
    monkeypatch.setattr(tailnet, "program", lambda: "/usr/bin/tailscale")

    def broken(*a, **k):
        raise OSError("no")
    monkeypatch.setattr(tailnet.subprocess, "run", broken)
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: [])
    assert tailnet.status(fresh=True)["state"] == "stopped"
    table = netaddr.classify([{"ip": "100.64.0.9", "name": "tailscale0", "up": True, "gateway": False}])
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: table)
    assert tailnet.status(fresh=True)["state"] == "unknown_cli"


def test_the_places_the_installers_use(monkeypatch, tmp_path):
    monkeypatch.setattr(tailnet.shutil, "which", lambda name: None)
    mac = tmp_path / "Tailscale"
    mac.write_text("x")
    monkeypatch.setattr(tailnet.osdep, "WINDOWS", False)
    monkeypatch.setattr(tailnet.osdep, "macos", lambda: True)
    monkeypatch.setattr(tailnet.os.path, "isfile", lambda path: path == "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    assert tailnet.program() == "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    monkeypatch.setattr(tailnet.osdep, "WINDOWS", True)
    monkeypatch.setenv("ProgramFiles", r"D:\Programs")
    monkeypatch.setattr(tailnet.os.path, "isfile", lambda path: path.endswith("tailscale.exe") and path.startswith("D:"))
    assert tailnet.program().startswith("D:") and tailnet.program().endswith("tailscale.exe")
    monkeypatch.setattr(tailnet.os.path, "isfile", lambda path: path == r"C:\Program Files\Tailscale\tailscale.exe")
    monkeypatch.delenv("ProgramFiles")
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("ProgramW6432", raising=False)
    assert tailnet.program() == r"C:\Program Files\Tailscale\tailscale.exe"


def test_the_module_never_names_a_command_that_changes_anything():
    from pathlib import Path
    text = Path(tailnet.__file__).read_text(encoding="utf-8")
    for word in ('"login"', '"set"', '"funnel"', '"serve"', '"down"', "pip install", "urlopen", "requests"):
        assert word not in text, word
