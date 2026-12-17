"""`askdb hub`: the same gate, and nothing printed that should not be."""
import asyncio
import io
import json
import re
import sys

import pytest

from askdb import cli, hub, hub_admin, hub_cli, netaddr, peer_wire
from askdb.hub_admin import DEFAULT_PASSWORD
from hubfix import Member

NEW = "a-better-one"


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: [])
    return tmp_path / "hubdata"


@pytest.fixture
def run(data, monkeypatch, capsys):
    def call(*words, password=DEFAULT_PASSWORD, stdin=None):
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin if stdin is not None else password + "\n"))
        cli.main(["hub", *words, "--data", str(data), "--password-stdin"])
        return capsys.readouterr().out

    return call


@pytest.fixture
def served(monkeypatch):
    """`serve` returns at once after listening."""
    real = hub_cli.run

    async def short(store, gate, address, port, stop=None):
        stop = asyncio.Event()
        stop.set()
        await real(store, gate, address, port, stop)

    monkeypatch.setattr(hub_cli, "run", short)


def test_choices_match_the_store():
    assert hub_cli.HOURS == hub.INVITE_HOURS and hub_cli.DIRECTORY == hub.DIRECTORY


def test_serve_first_run_is_loopback_only_and_prints_the_firewall(run, data, served):
    out = run("serve", "--port", "20731")
    assert "127.0.0.1" in out and hub_admin.DEFAULT_WARNING in out
    assert "방화벽" in out and hub_admin.HubAdmin(data).state() == "ready"
    assert not re.search(rf"(?<![0-9A-Za-z.]){DEFAULT_PASSWORD}(?![0-9A-Za-z])", out.replace(str(data), ""))
    with pytest.raises(SystemExit) as found:
        run("serve", "--address", "all")
    assert "127.0.0.1" in str(found.value) and DEFAULT_PASSWORD not in str(found.value)


def test_commands_need_the_password_and_a_folder(run, data):
    with pytest.raises(SystemExit) as found:
        run("members")
    assert "serve" in str(found.value)
    run("password", stdin=f"{DEFAULT_PASSWORD}\n{NEW}\n")
    for words in (("members",), ("stats",), ("invite",), ("backup", str(data / "x.zip")),
                  ("members", "remove", "0" * 16)):
        with pytest.raises(SystemExit) as found:
            run(*words, password="wrong")
        assert "비밀번호" in str(found.value)
    assert "등록한 PC가 없습니다" in run("members", password=NEW)


def test_members_stats_invite_and_backup(run, data, tmp_path):
    run("password", stdin=f"{DEFAULT_PASSWORD}\n{NEW}\n")
    with pytest.raises(SystemExit) as found:
        run("invite", password=NEW)  # nothing is listening
    assert "serve" in str(found.value)
    store = hub.Hub(data)
    with store.serve_lock():
        store.set_listening({"address": "127.0.0.1", "port": 20732, "host": "", "ips": ["127.0.0.1"]})
        out = run("invite", "--hours", "1", password=NEW)
    code = out.splitlines()[0]
    member = Member("새 PC")
    invite, body = member.body(code)
    assert invite.port == 20732 and code.startswith(peer_wire.HUB)
    body, digits = member.proof(store, invite, body)
    store.enrol(body)
    assert digits in run("members", "list", password=NEW)
    run("members", "approve", member.id, password=NEW)
    assert store.member(member.id)["state"] == "active"
    run("members", "block", member.id, password=NEW)
    assert "차단" in run("members", password=NEW)
    assert member.id in run("stats", password=NEW)
    target = tmp_path / "backup.zip"
    run("backup", str(target), password=NEW)
    assert target.is_file() and target.stat().st_size > 100
    run("members", "remove", member.id, password=NEW)
    with pytest.raises(SystemExit):
        run("members", "remove", member.id, password=NEW)
    with pytest.raises(SystemExit):
        run("members", "approve", password=NEW)


def test_a_damaged_admin_file_stops_everything(run, data):
    run("password", stdin=f"{DEFAULT_PASSWORD}\n{NEW}\n")
    (data / "admin.json").unlink()
    for words in (("serve",), ("members",), ("password",)):
        with pytest.raises(SystemExit) as found:
            run(*words, password=DEFAULT_PASSWORD)
        assert "admin.json" in str(found.value)
    assert not (data / "admin.json").exists()


def test_mailbox_and_directory_flags_hold_for_that_run(run, data, monkeypatch):
    seen = []

    async def note(store, gate, address, port, stop=None):
        seen.append((store.settings()["mailbox"], store.settings()["directory"], address))

    monkeypatch.setattr(hub_cli, "run", note)
    run("serve", "--no-mailbox", "--directory", "closed")
    assert seen == [(False, "closed", "127.0.0.1")] and hub.Hub(data).settings()["mailbox"] is True


def test_typed_password_is_read_with_getpass(data, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr("getpass.getpass", lambda prompt: asked.append(prompt) or "wrong")
    with pytest.raises(SystemExit):
        cli.main(["hub", "password", "--data", str(data)])
    assert asked == ["지금 비밀번호: "]
    assert json.loads((data / "admin.json").read_text())["fails"] == 1
