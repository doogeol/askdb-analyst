"""`desktop.json`, the one-app lock and the launcher's own server."""
import json
import os
import socket
import stat
import urllib.error
import urllib.request

import pytest

from askdb import deskconf, launchpad, link, osdep, web


def test_the_file_is_private_and_keeps_what_it_does_not_know(tmp_path):
    (tmp_path / "desktop.json").write_text(json.dumps({"future": 1, "open": ["local", "gone"]}))
    config = deskconf.Config(tmp_path)
    assert not config.first_run and config.ask_at_start and not config.login_start
    assert config.remembered() == ["local"]
    entry = config.put({"label": "분석", "host": "me@10.0.3.7", "extra": "x"})
    saved = json.loads((tmp_path / "desktop.json").read_text(encoding="utf-8"))
    assert saved["future"] == 1 and saved["version"] == 1 and saved["connections"] == [entry]
    assert "extra" not in entry and entry["askdb"] == link.DEFAULT_ASKDB and entry["port"] is None
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "desktop.json").stat().st_mode) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["desktop.json"]


def test_a_damaged_file_is_set_aside(tmp_path):
    (tmp_path / "desktop.json").write_text("{oops")
    config = deskconf.Config(tmp_path)
    assert config.first_run and config.data == {}
    assert (tmp_path / "desktop.damaged").read_text() == "{oops"


def test_changing_where_a_connection_goes_forgets_what_was_learnt(tmp_path):
    config = deskconf.Config(tmp_path)
    entry = config.put({"label": "a", "host": "db01"})
    config.update(entry["id"], socket="/run/http.sock", version="0.8.1", local_port=18765)
    config.put({"id": entry["id"], "label": "새 이름", "host": "db01"})
    assert config.get(entry["id"])["socket"] == "/run/http.sock"
    config.put({"id": entry["id"], "label": "새 이름", "host": "db02"})
    found = config.get(entry["id"])
    assert "socket" not in found and found["local_port"] == 18765 and len(config.servers()) == 1
    config.set(open=[entry["id"], "local"])
    config.keep_place(entry["id"], {"x": 1, "y": 2, "width": 800, "height": 700}, 1.1)
    config.remove(entry["id"])
    assert config.servers() == [] and config.remembered() == ["local"] and config.places() == {}


@pytest.mark.parametrize("fields", [{"label": "", "host": "a"}, {"label": "a" * 61, "host": "a"},
                                    {"label": "a", "host": "a b"}, {"label": "a", "host": "a", "port": "0"},
                                    {"label": "a", "host": "a", "port": "22x"},
                                    {"label": "a", "host": "a", "askdb": "a; rm"}])
def test_what_a_form_may_not_say(fields):
    with pytest.raises(ValueError):
        deskconf.check(fields)


def test_a_place_that_makes_no_sense_is_not_used(tmp_path):
    config = deskconf.Config(tmp_path)
    config.data["places"] = {"local": {"x": "1", "y": 2, "width": 5, "height": 700, "zoom": 40}}
    assert config.place("local") == {} and config.place("other") == {}


def test_one_app_per_account(tmp_path):
    shown = []
    first, second = deskconf.Instance(tmp_path), deskconf.Instance(tmp_path)
    assert first.acquire(shown.append)
    try:
        assert not second.acquire(shown.append) and second.hand_over("launcher")
        if os.name != "nt":
            assert stat.S_IMODE((tmp_path / "desktop.lock").stat().st_mode) == 0o600
        with open(tmp_path / "desktop.lock", "rb") as held:  # Windows refuses reads of the locked byte 0
            held.seek(1)
            note = json.loads(held.read(400))
        with socket.create_connection(("127.0.0.1", note["port"])) as sock:  # without the nonce
            sock.sendall(b'{"nonce":"guess","show":"launcher"}')
            assert sock.recv(2) == b""
        assert shown == ["launcher"]
    finally:
        first.release()
    assert not second.hand_over() and second.acquire(shown.append)
    second.release()


def test_the_launchers_server_hands_out_the_apps_own_files_and_nothing_else(tmp_path):
    server = launchpad.Server().start()
    try:
        def get(path, host=None):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            request = urllib.request.Request(server.url + path, headers={"Host": host} if host else {})
            try:
                with opener.open(request, timeout=5) as response:
                    return response.status, response.headers, response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.headers, b""
        status, headers, body = get("")
        assert status == 200 and body == (launchpad.STATIC / "launcher.html").read_bytes()
        assert headers["Content-Security-Policy"] == launchpad.POLICY
        status, headers, body = get("static/ui.js")
        assert status == 200 and headers["Content-Type"].startswith("text/javascript")
        assert body == (web.STATIC / "ui.js").read_bytes()
        status, headers, body = get("static/askdb.svg")
        assert status == 200 and headers["Content-Type"].startswith("image/svg+xml")
        assert body == (web.STATIC / "askdb.svg").read_bytes()
        for path in ("static/../web.py", "static/%2e%2e/web.py", "api/status", "static/", "shim.js"):
            assert get(path)[0] == 404, path
        assert get("", host="example.com")[0] == 400
    finally:
        server.stop()


def test_the_launcher_uses_the_apps_icons_and_no_others():
    index = (web.STATIC / "index.html").read_text(encoding="utf-8")
    page = (web.STATIC / "launcher.html").read_text(encoding="utf-8")
    symbols = [line for line in page.splitlines() if "<symbol " in line]
    assert symbols and all(line in index for line in symbols)
    styles = (web.STATIC / "launcher.css").read_text(encoding="utf-8")
    assert "#" not in styles and "rgb" not in styles  # no colour of its own
