"""The password gate: every way around it."""
import json
import os

import pytest

from askdb import hub, hub_admin
from askdb.hub_admin import DEFAULT_PASSWORD

NEW = "a-better-one"


class Clock:
    def __init__(self):
        self.at, self.mono = 1_800_000_000.0, 100.0

    def __call__(self):
        return self.at


def gate(folder, clock=None):
    clock = clock or Clock()
    return hub_admin.HubAdmin(folder, clock=clock, monotonic=lambda: clock.mono), clock


def fails(call, *args):
    with pytest.raises(hub_admin.AdminError) as found:
        call(*args)
    return found.value


def test_first_setup_accepts_the_initial_password_once(tmp_path):
    g, _ = gate(tmp_path / "hub")
    assert g.state() == "fresh" and not g.on and g.default_password and not (tmp_path / "hub").exists()
    g.unlock(DEFAULT_PASSWORD)
    assert g.state() == "ready" and hub.has_data(tmp_path / "hub") and not g.on
    record = json.loads((tmp_path / "hub" / "admin.json").read_text())
    assert record["changed"] is False and record["n"] == 2 ** 14 and DEFAULT_PASSWORD not in json.dumps(record)
    if os.name != "nt":
        assert (tmp_path / "hub" / "admin.json").stat().st_mode & 0o777 == 0o600
    g.change(DEFAULT_PASSWORD, NEW)
    assert fails(g.unlock, DEFAULT_PASSWORD).code == "bad_password" and g.unlock(NEW)
    assert not g.default_password
    assert json.loads((tmp_path / "hub" / "admin.json").read_text())["salt"] != record["salt"]


def test_no_fallback_when_admin_json_is_lost_or_damaged(tmp_path):
    g, _ = gate(tmp_path)
    g.turn_on(DEFAULT_PASSWORD)
    g.change(DEFAULT_PASSWORD, NEW)
    admin = tmp_path / "admin.json"
    good = admin.read_text()
    for damaged in (None, "", "{", "[]", "{}", json.dumps({"fails": 0}),
                    good.replace('"n": 16384', '"n": 2'), good.replace('"on": true', '"on": "yes"')):
        if damaged is None:
            admin.unlink()
        else:
            admin.write_text(damaged)
        assert g.state() == "broken" and not g.on
        for password in (DEFAULT_PASSWORD, NEW):
            assert fails(g.unlock, password).code == "broken"
            assert fails(g.turn_on, password).code == "broken"
        assert "폴더를 지우세요" in g.problem()
    assert fails(g.turn_off).code == "broken"
    for path in ("hub.sqlite3", "identity.json", "blobs", "hub.log"):
        import shutil
        target = tmp_path / path
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    admin.unlink(missing_ok=True)
    assert g.state() == "fresh"


def test_wrong_tries_wait_and_persist(tmp_path):
    g, clock = gate(tmp_path)
    g.unlock(DEFAULT_PASSWORD)
    for _ in range(hub_admin.FREE_TRIES):
        assert fails(g.check, "nope").wait == 0
    assert fails(g.check, "nope").wait == 2
    assert fails(g.check, DEFAULT_PASSWORD).wait == 2  # even the right one waits
    again, _ = gate(tmp_path, clock)  # a restart, or another process
    assert again.wait() == 2 and fails(again.check, DEFAULT_PASSWORD).code == "bad_password"
    clock.at += 3
    assert fails(again.check, "nope").wait == 4
    for _ in range(20):
        clock.at += 3601
        last = fails(again.check, "nope").wait
    assert last == hub_admin.DELAY_MOST
    clock.at += 3601
    again.check(DEFAULT_PASSWORD)
    assert again.wait() == 0 and fails(again.check, "nope").wait == 0


def test_guesses_on_a_fresh_folder_are_counted_too(tmp_path):
    g, clock = gate(tmp_path / "x")
    for _ in range(hub_admin.FREE_TRIES + 1):
        fails(g.unlock, "guess")
    assert g.state() == "fresh" and g.wait() == 2
    assert fails(g.unlock, DEFAULT_PASSWORD).code == "bad_password"
    clock.at += 3
    assert g.unlock(DEFAULT_PASSWORD)


def test_passwords_that_are_not_strings(tmp_path):
    g, _ = gate(tmp_path)
    for bad in (None, 2541, [DEFAULT_PASSWORD], "x" * 2000):
        assert fails(g.unlock, bad).code == "bad_password"


def test_change_needs_the_current_and_a_real_new_one(tmp_path):
    g, _ = gate(tmp_path)
    keep, other = g.unlock(DEFAULT_PASSWORD), g.unlock(DEFAULT_PASSWORD)
    assert fails(g.change, DEFAULT_PASSWORD, "abc").code == "too_short"
    assert fails(g.change, DEFAULT_PASSWORD, DEFAULT_PASSWORD).code == "too_short"
    assert fails(g.change, "wrong", NEW).code == "bad_password"
    g.change(DEFAULT_PASSWORD, NEW, keep=keep)
    assert g.session_ok(keep) and not g.session_ok(other)


def test_sessions_idle_out_and_lock(tmp_path):
    g, clock = gate(tmp_path)
    token = g.unlock(DEFAULT_PASSWORD)
    clock.mono += hub_admin.IDLE - 1
    assert g.session_ok(token)  # and counts from now again
    clock.mono += hub_admin.IDLE - 1
    assert g.session_ok(token)
    clock.mono += hub_admin.IDLE
    assert not g.session_ok(token)
    token = g.unlock(DEFAULT_PASSWORD)
    g.lock(token)
    assert not g.session_ok(token) and not g.session_ok(None) and not g.session_ok("x")
    token = g.unlock(DEFAULT_PASSWORD)
    fresh, _ = gate(tmp_path)  # a restart
    assert not fresh.session_ok(token)


def test_turning_on_and_off(tmp_path):
    g, _ = gate(tmp_path)
    assert fails(g.turn_on, "wrong").code == "bad_password" and not g.on
    g.turn_on(DEFAULT_PASSWORD)
    assert g.on
    g.turn_off()
    assert not g.on and g.state() == "ready"


def test_only_loopback_with_the_initial_password(tmp_path):
    g, _ = gate(tmp_path)
    g.unlock(DEFAULT_PASSWORD)
    g.check_listen("127.0.0.1")
    for address in ("10.0.0.5", "all", "100.64.0.1"):
        assert fails(g.check_listen, address).code == "default_password"
    g.change(DEFAULT_PASSWORD, NEW)
    g.check_listen("all")


def test_restoring_never_brings_the_initial_password_back(tmp_path):
    g, _ = gate(tmp_path)
    g.turn_on(DEFAULT_PASSWORD)
    old = json.loads((tmp_path / "admin.json").read_text())
    g.change(DEFAULT_PASSWORD, NEW)
    token = g.unlock(NEW)
    g.apply_restored(old)
    assert g.on and g.unlock(NEW) and not g.session_ok(token)
    g.apply_restored({"on": True})  # nonsense keeps what there is
    assert g.unlock(NEW)
    other, _ = gate(tmp_path / "b")
    other.turn_on(DEFAULT_PASSWORD)
    other.change(DEFAULT_PASSWORD, "other-password")
    changed = json.loads((tmp_path / "b" / "admin.json").read_text())
    g.turn_off()
    g.apply_restored({**changed, "on": True})
    assert not g.on and g.unlock("other-password")  # the backup's password, this PC's switch
