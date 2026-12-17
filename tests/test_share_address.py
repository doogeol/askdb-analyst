"""Which address a link says (the PC's own, typed by the person, never a virtual adapter by default) and
how long it lives. Fake interface tables stand in for a corporate laptop; no real network is read."""
from __future__ import annotations

import json
import re
import time

import pytest

from askdb import netaddr, share
from tests.test_share_link import (BOOKS, HERE, REL, client, closed, free_port, get, make, path_of, project,  # noqa: F401
                                   switch_on, write, only_here)  # noqa: F401
from tests.test_wiki_assets import API  # noqa: F401


def adapter(ip, name, description="", up=True, gateway=False, dns=""):
    return {"ip": ip, "name": name, "description": description, "up": up, "gateway": gateway, "dns_suffix": dns}


LAPTOP = [
    adapter("172.28.208.1", "vEthernet (WSL)", "Hyper-V Virtual Ethernet Adapter", gateway=False),
    adapter("172.17.0.1", "vEthernet (Docker NAT)", "Hyper-V Virtual Ethernet Adapter #2"),
    adapter("192.168.0.23", "Wi-Fi", "Intel(R) Wi-Fi 6 AX201", gateway=True, dns="company.local"),
    adapter("10.8.0.5", "Corp VPN", "Cisco AnyConnect Secure Mobility Client Virtual Miniport Adapter", gateway=False),
    adapter("100.101.12.7", "Tailscale", "Tailscale Tunnel"),
    adapter("169.254.77.8", "Ethernet 2", "Realtek PCIe GbE", up=False),
    adapter("127.0.0.1", "Loopback Pseudo-Interface 1"),
]


def by_ip(items):
    return {item["ip"]: item for item in items}


def test_a_corporate_laptop_default_is_the_gateway_adapter_never_a_virtual_one():
    found = netaddr.classify(LAPTOP)
    table = by_ip(found)
    assert "127.0.0.1" not in table
    assert [item["ip"] for item in found if item["recommended"]] == ["192.168.0.23"]
    assert netaddr.default_address(found) == "192.168.0.23" and found[0]["ip"] == "192.168.0.23"
    assert table["192.168.0.23"]["group"] == "personal"
    assert table["172.28.208.1"]["group"] == table["172.17.0.1"]["group"] == "virtual"
    assert "가상 어댑터: 다른 사람이 열 수 없을 수 있습니다" in table["172.17.0.1"]["warning"]
    assert table["172.17.0.1"]["usable"] and not table["172.17.0.1"]["recommended"]
    assert table["10.8.0.5"]["group"] == "vpn" and table["100.101.12.7"]["group"] == "tailscale"
    assert "Tailscale" in table["100.101.12.7"]["label"]
    assert table["169.254.77.8"]["group"] == "linklocal" and not table["169.254.77.8"]["usable"]


def test_a_172_address_is_personal_only_when_it_is_the_gateway_adapter():
    office = [adapter("172.20.5.9", "이더넷", "Intel Ethernet", gateway=True), adapter("172.17.0.1", "docker0")]
    found = by_ip(netaddr.classify(office))
    assert found["172.20.5.9"]["group"] == "personal" and found["172.20.5.9"]["recommended"]
    assert found["172.17.0.1"]["group"] == "virtual" and not found["172.17.0.1"]["recommended"]


def test_vpn_with_and_without_a_gateway_and_when_nothing_ordinary_is_up():
    with_gateway = [adapter("10.9.9.9", "GlobalProtect", "PANGP Virtual Ethernet Adapter", gateway=True)]
    assert netaddr.default_address(netaddr.classify(with_gateway)) == "10.9.9.9"
    without = [adapter("10.9.9.9", "GlobalProtect", "PANGP Virtual Ethernet Adapter")]
    assert netaddr.default_address(netaddr.classify(without)) is None, "a tunnel nobody said holds the route is not guessed"
    only_virtual = [adapter("172.17.0.1", "vEthernet (WSL)")]
    assert netaddr.default_address(netaddr.classify(only_virtual)) is None, "never a virtual adapter by default"
    down = [adapter("192.168.0.23", "Wi-Fi", up=False, gateway=True)]
    assert netaddr.default_address(netaddr.classify(down)) is None
    assert "연결이 끊긴" in netaddr.classify(down)[0]["warning"]
    two = [adapter("192.168.1.5", "이더넷 2", gateway=False), adapter("192.168.0.23", "Wi-Fi", gateway=True)]
    assert netaddr.default_address(netaddr.classify(two)) == "192.168.0.23"


def test_public_addresses_are_listed_but_unusable():
    found = netaddr.classify([adapter("8.8.4.4", "Ethernet", gateway=True)])
    assert found[0]["kind"] == "public" and not found[0]["usable"] and netaddr.default_address(found) is None


def test_powershell_json_is_read_with_korean_names_and_one_adapter():
    text = json.dumps([{"name": "이더넷", "desc": "Realtek", "up": True, "ips": ["10.1.2.3"], "gw": ["10.1.2.1"], "dns": "corp.local"},
                       {"name": "vEthernet (WSL)", "desc": "Hyper-V", "up": True, "ips": "172.30.0.1", "gw": [], "dns": ""}])
    found = netaddr.parse_powershell(text)
    assert [(i["ip"], i["gateway"], i["name"]) for i in found] == [("10.1.2.3", True, "이더넷"), ("172.30.0.1", False, "vEthernet (WSL)")]
    assert netaddr.parse_powershell(json.dumps({"name": "x", "desc": "", "up": True, "ips": ["10.0.0.4"], "gw": ["10.0.0.1"]}))[0]["ip"] == "10.0.0.4"
    assert netaddr.parse_powershell("not json") == [] and netaddr.parse_powershell("[1, null]") == []


MAC = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.0.14 netmask 0xffffff00 broadcast 192.168.0.255
\tstatus: active
bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.64.1 netmask 0xffffff00 broadcast 192.168.64.255
\tstatus: active
en5: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 10.5.5.5 netmask 0xffffff00 broadcast 10.5.5.255
\tstatus: inactive
"""


def test_ifconfig_and_ip_output_are_read():
    found = netaddr.parse_ifconfig(MAC, "en0")
    assert [(i["name"], i["ip"], i["up"], i["gateway"]) for i in found] == [
        ("lo0", "127.0.0.1", True, False), ("en0", "192.168.0.14", True, True),
        ("bridge100", "192.168.64.1", True, False), ("en5", "10.5.5.5", False, False)]
    assert netaddr.default_address(netaddr.classify(found)) == "192.168.0.14"
    assert by_ip(netaddr.classify(found))["192.168.64.1"]["group"] == "virtual"
    linux = ("1: lo    inet 127.0.0.1/8 scope host lo\n2: eth0    inet 10.0.2.15/24 brd 10.0.2.255 scope global eth0\n"
             "3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\n")
    found = netaddr.parse_ip_addr(linux, "eth0")
    assert [(i["name"], i["gateway"]) for i in found] == [("lo", False), ("eth0", True), ("docker0", False)]
    assert netaddr.default_address(netaddr.classify(found)) == "10.0.2.15"


@pytest.mark.parametrize("text, expect", [
    ("10.12.34.56", "10.12.34.56"), (" 192.168.0.9 ", "192.168.0.9"), ("PC-Name.Company.Local", "pc-name.company.local"),
    ("pc-01", "pc-01"), ("pc.company.local.", "pc.company.local"), ("::1", "::1"), ("2001:db8::7", "2001:db8::7"),
    ("[2001:db8::7]", "2001:db8::7"), ("172.17.0.1", "172.17.0.1"), ("8.8.8.8", "8.8.8.8")])
def test_a_host_is_accepted_by_its_format(text, expect):
    assert netaddr.clean_host(text) == expect


@pytest.mark.parametrize("text", [
    "", "   ", "http://10.0.0.1", "10.0.0.1/path", "10.0.0.1:8780", "pc.company.local:80", "a b", "pc..company", "..", "../etc",
    "-pc", "pc-", "pc_name.local", "pc.local/", "user@pc", "pc?x=1", "pc#a", "한글.회사.local", "ｐｃ.local", "pc‮.local", "pc​.local",
    "pc\n.local", "10.0.0", "10.0.0.256", "0x7f.0.0.1", "2130706433", "010.0.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.1",
    "a" * 64 + ".local", ("a." * 130) + "b", "::", "::ffff:10.0.0.1", "fe80::1%eth0", "1.2.3.4.", "%41", "pc\\share", "pc;ls", "pc`id`",
    None, 5, ["a"]])
def test_a_hostile_or_malformed_host_is_refused(text):
    with pytest.raises(netaddr.BadHost):
        netaddr.clean_host(text)


def test_warnings_for_a_typed_host_never_block():
    local = netaddr.classify(LAPTOP)
    assert netaddr.host_warnings("10.50.1.1", local)[0].startswith("이 PC의 어댑터에는 없는 주소")
    assert "가상 어댑터 주소일 수 있습니다" in netaddr.host_warnings("172.20.0.4", local)[0]
    assert "이 PC 안에서만" in netaddr.host_warnings("127.0.0.1", local)[0]
    assert "가상 어댑터 주소일 수 있습니다" in netaddr.host_warnings("169.254.1.1", local)[0]
    assert netaddr.host_warnings("192.168.0.23", local) == [] and netaddr.host_warnings("pc.company.local", local) == []
    assert netaddr.url_host("2001:db8::7") == "[2001:db8::7]" and netaddr.url_host("10.0.0.1") == "10.0.0.1"


# --- the screen's API -------------------------------------------------------------------------------

@pytest.fixture
def laptop(monkeypatch):
    table = netaddr.classify(LAPTOP + [adapter(HERE.replace("127", "127"), "x")][:1])
    monkeypatch.setattr(share, "candidates", lambda: table)
    return table


def test_the_default_when_turned_on_is_the_personal_address_and_a_virtual_one_must_be_chosen(project, laptop, monkeypatch):
    with client(project) as c:
        # 192.168.0.23 is not on this machine; the listener is not started without a link, so the default is only stored
        reply = c.put("/api/share", json={"enabled": True, "consent": True, "port": free_port()})
        assert reply.status_code == 200 and reply.json()["address"] == "192.168.0.23"
        shown = {a["ip"]: a for a in reply.json()["addresses"]}
        assert shown["172.17.0.1"]["warning"] and not shown["172.17.0.1"]["recommended"]
        assert shown["192.168.0.23"]["recommended"]


def test_with_only_virtual_adapters_nothing_is_chosen_for_the_person(project, monkeypatch):
    monkeypatch.setattr(share, "candidates", lambda: netaddr.classify([adapter("172.17.0.1", "vEthernet (WSL)")]))
    with client(project) as c:
        reply = c.put("/api/share", json={"enabled": True, "consent": True})
        assert reply.status_code == 409 and "주소" in reply.json()["error"]
        assert share.settings()["enabled"] is False


def test_a_typed_host_is_saved_shown_in_links_and_bad_ones_are_refused(project, monkeypatch):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        for bad in ("http://10.0.0.5", "10.0.0.5:80", "a b", "../x", "pc.local/x", "한글"):
            reply = c.put("/api/share", json={"host": bad})
            assert reply.status_code == 400, bad
        assert c.get("/api/share").json()["host"] is None
        reply = c.put("/api/share", json={"host": "PC-Name.Company.Local"})
        assert reply.status_code == 200 and reply.json()["host"] == "pc-name.company.local"
        assert json.loads(share.settings_path().read_text("utf-8"))["host"] == "pc-name.company.local"
        made, _ = make(c)
        url = made.json()["url"]
        assert url.startswith(f"http://pc-name.company.local:{port}/s/")
        assert get(port, path_of(url))[0] == 200, "the listener holds this PC's address whatever the link says"
        assert c.get("/api/share").json()["shown_host"] == "pc-name.company.local"
        row = c.get(BOOKS).json()["links"][0]
        assert row["host"] == "pc-name.company.local" and row["host_changed"] is False
        assert c.put("/api/share", json={"host": ""}).json()["host"] is None


def test_a_link_made_with_an_old_host_warns_and_one_click_remakes_it(project):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        c.put("/api/share", json={"host": "10.50.1.1"})
        made = make(c)[0].json()
        c.put("/api/share", json={"host": "10.50.1.2"})
        row = c.get(BOOKS).json()["links"][0]
        assert row["host_changed"] is True and row["host"] == "10.50.1.1"
        again = c.post(f"{BOOKS}/{made['id']}/rotate", json={}).json()["url"]
        assert again.startswith(f"http://10.50.1.2:{port}/s/")
        assert get(port, path_of(again))[0] == 200 and get(port, path_of(made["url"]))[0] == 404
        assert c.get(BOOKS).json()["links"][0]["host_changed"] is False


def test_the_self_test_says_what_it_proves(project):
    write(project, REL, "본문")
    with client(project) as c:
        assert "열려 있는 링크가 없어" in c.post("/api/share/selftest", json={}).json()["message"]
        port = switch_on(c)
        make(c)
        got = c.post("/api/share/selftest", json={}).json()
        assert got["ok"] and "다른 PC에서 열리는지는 그 PC에서 직접 열어 봐야 압니다" in got["message"]
        c.put("/api/share", json={"host": "nope.invalid"})
        got = c.post("/api/share/selftest", json={}).json()
        assert not got["ok"] and "nope.invalid" in got["message"]
        assert get(port, "/s/" + "x" * 43)[0] == 404


def test_the_listener_never_binds_the_typed_host_unless_it_is_this_pcs_own(project):
    sharing_cls = share.Sharing
    conf = {"host": "10.99.99.99", "address": HERE}
    assert sharing_cls.bind_address(conf) == HERE
    assert sharing_cls.bind_address({"host": "0.0.0.0", "address": HERE}) == HERE
    assert sharing_cls.bind_address({"host": None, "address": None}) is None


# --- expiry ------------------------------------------------------------------------------------------

def test_presets_a_custom_date_and_the_default():
    now = 1_000_000.0
    for key, seconds in (("1h", 3600), ("8h", 8 * 3600), ("1d", 86400), ("3d", 3 * 86400), ("7d", 7 * 86400), ("30d", 30 * 86400)):
        assert share.resolve_expiry(key, now) == (now + seconds, False)
    assert share.resolve_expiry("custom", now, now + 5000) == (now + 5000, False)
    for bad in (now - 5, now + 30, now + 366 * 86400, "x", None, float("nan"), float("inf"), True and None):
        with pytest.raises(share.ShareError):
            share.resolve_expiry("custom", now, bad)
    with pytest.raises(share.ShareError):
        share.resolve_expiry("2d", now)
    with pytest.raises(share.ShareError, match="무기한"):
        share.resolve_expiry("unlimited", now)
    assert share.resolve_expiry("unlimited", now, allow_unlimited=True) == (share.FOREVER, True)
    assert share.settings()["default_expiry"] == "7d"
    for unsure in (float("inf"), float("nan")):  # Clock.now() while the clock is not believed: no link without an end
        with pytest.raises(share.ShareError) as caught:
            share.resolve_expiry("7d", unsure)
        assert caught.value.status == 409
    assert not share.live({"expires": float("inf")}, now), "a stored inf is never live"


def test_unlimited_needs_its_switch_and_the_default_can_be_set(project):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        assert make(c, "unlimited")[0].status_code == 400
        assert c.put("/api/share", json={"default_expiry": "unlimited"}).status_code == 400
        assert c.put("/api/share", json={"allow_unlimited": True, "default_expiry": "unlimited"}).status_code == 200
        made, _ = make(c, "unlimited")
        assert made.status_code == 201 and get(port, path_of(made.json()["url"]))[0] == 200
        row = c.get(BOOKS).json()["links"][0]
        assert row["unlimited"] and row["left"] is None and row["expires"] is None and not row["expired"]
        assert c.put("/api/share", json={"allow_unlimited": False, "default_expiry": "3d"}).json()["default_expiry"] == "3d"
        assert closed(port), "turning '무기한 링크 허용' off stops a link without an end"
        assert not c.get(BOOKS).json()["links"][0]["running"]
        assert c.put("/api/share", json={"default_expiry": "2d"}).status_code == 400


def test_a_custom_date_when_making_a_link(project):
    write(project, REL, "본문")
    with client(project) as c:
        switch_on(c)
        build = c.post(API + "/share/build", json={"path": REL}).json()["build"]
        for at in (time.time() - 10, time.time() + 400 * 86400, "tomorrow", None):
            assert c.post(BOOKS, json={"build": build, "expires": "custom", "at": at}).status_code == 400
        want = time.time() + 2 * 86400
        assert c.post(BOOKS, json={"build": build, "expires": "custom", "at": want}).status_code == 201
        assert abs(share.rows(project)[0]["expires"] - want) < 1


def test_the_expiry_changes_later_and_the_address_stays(project):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        made = make(c, "1d")[0].json()
        before = share.rows(project)[0]["expires"]
        url = f"{BOOKS}/{made['id']}/expiry"
        assert c.put(url, json={"delta": 86400}).status_code == 200
        assert share.rows(project)[0]["expires"] == pytest.approx(before + 86400, abs=2)
        assert c.put(url, json={"delta": -2 * 86400}).status_code == 400, "an end in the past is not set"
        assert c.put(url, json={"delta": -3600}).status_code == 200
        assert c.put(url, json={"expires": "custom", "at": time.time() + 9 * 3600}).status_code == 200
        assert abs(share.rows(project)[0]["expires"] - (time.time() + 9 * 3600)) < 5
        assert c.put(url, json={"expires": "custom", "at": time.time() + 400 * 86400}).status_code == 400
        assert c.put(url, json={"expires": "unlimited"}).status_code == 400
        assert c.put(url, json={"delta": 10 ** 9}).status_code == 400
        assert c.put(f"{BOOKS}/snope/expiry", json={"delta": 1}).status_code == 404
        assert get(port, path_of(made["url"]))[0] == 200, "the same link still opens"


def test_the_boundary_a_410_page_and_a_week_in_the_list(project, monkeypatch):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        made = make(c, "1h")[0].json()
        path, sid = path_of(made["url"]), made["id"]
        end = share.rows(project)[0]["expires"]
        app = c.app.state.sharing.listener.app
        app.clock = lambda: end - 1
        assert get(port, path)[0] == 200
        app.clock = lambda: end
        status, _, body = get(port, path)
        assert status == 410 and "기한이 지난 링크입니다".encode() in body
        assert get(port, "/s/" + "x" * 43)[0] == 404, "an unknown link stays a 404"
        monkeypatch.setattr(share.time, "time", lambda: end + 5)
        monkeypatch.setattr(c.app.state.sharing.clock, "wall", lambda: end + 5)
        c.portal.call(c.app.state.sharing.tick)
        assert not share.snapshot_path(project, sid).exists(), "the file is removed"
        listed = c.get(BOOKS).json()["links"]
        assert [(row["id"], row["expired"], row["running"]) for row in listed] == [(sid, True, False)]
        assert c.post(f"{BOOKS}/{sid}/rotate", json={}).status_code == 409
        assert c.put(f"{BOOKS}/{sid}/expiry", json={"delta": 86400}).status_code == 409
        monkeypatch.setattr(share.time, "time", lambda: end + share.EXPIRED_KEEP + 5)
        share.sweep(project)
        assert share.rows(project) == []


def test_an_ended_link_is_opened_again_with_a_new_end(project, monkeypatch):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        made = make(c, "1h")[0].json()
        path, sid = path_of(made["url"]), made["id"]
        end = share.rows(project)[0]["expires"]
        monkeypatch.setattr(share.time, "time", lambda: end + 5)
        monkeypatch.setattr(c.app.state.sharing.clock, "wall", lambda: end + 5)
        c.portal.call(c.app.state.sharing.tick)
        assert closed(port), "nothing left to serve"
        build = c.post(API + "/share/build", json={"path": REL}).json()["build"]
        assert c.post(f"{BOOKS}/{sid}/reopen", json={"build": build, "expires": "1d"}).status_code == 200
        row = c.get(BOOKS).json()["links"][0]
        assert not row["expired"] and row["running"]
        assert get(port, path)[0] == 200, "the address sent out before is the same"
        assert c.post(f"{BOOKS}/{sid}/reopen", json={"build": build, "expires": "1d"}).status_code == 409, "still open"


def test_a_clock_set_back_does_not_revive_links_until_confirmed(project, monkeypatch):
    write(project, REL, "본문")
    state = {"now": time.time()}
    with client(project) as c:
        sharing = c.app.state.sharing
        sharing.clock.wall = lambda: state["now"]
        port = switch_on(c)
        made = make(c, "1h")[0].json()
        path = path_of(made["url"])
        assert get(port, path)[0] == 200
        state["now"] += 7200  # two hours on: over
        assert get(port, path)[0] == 410
        state["now"] -= 7200 + 3600  # set back by an hour: the link would look alive again
        assert get(port, path)[0] == 410, "not revived"
        c.portal.call(sharing.tick)
        shown = c.get("/api/share").json()
        assert shown["clock_unsure"] and shown["problem"] == share.CLOCK_UNSURE
        assert make(c)[0].status_code == 409
        assert c.post("/api/share/clock", json={}).status_code == 200
        assert not c.get("/api/share").json()["clock_unsure"]
        c.portal.call(sharing.tick)
        # the link's end stayed an absolute time: after confirming, an hour before its end it would be honest to open again
        assert json.loads(share.Clock._path().read_text("utf-8"))["seen"] > 0


def test_small_clock_steps_are_believed():
    now = {"t": 10_000.0, "m": 100.0}
    clock = share.Clock(wall=lambda: now["t"], steady=lambda: now["m"])
    assert clock.check() and clock.now() == 10_000.0
    now["t"] -= 120  # two minutes back: normal time sync
    assert clock.check()
    now["t"] -= 600
    assert not clock.check() and clock.now() == float("inf")
    clock.confirm()
    assert clock.check()
    now["t"], now["m"] = now["t"] + 3600, now["m"] + 3600
    assert clock.check()


def test_the_restart_clock_is_read_from_its_file(project):
    clock = share.Clock(wall=lambda: 50_000.0)
    clock.check()
    clock.save(50_000.0)
    later = share.Clock(wall=lambda: 40_000.0)
    assert later.seen == 50_000.0 and not later.check()


# --- static checks of the screens --------------------------------------------------------------------

STATIC = __import__("pathlib").Path(__file__).resolve().parent.parent / "askdb" / "static"


def test_the_screens_have_the_new_words_and_no_inner_html():
    settings, dialog = (STATIC / "sharesettings.js").read_text("utf-8"), (STATIC / "wikishare.js").read_text("utf-8")
    mode = (STATIC / "sharemode.js").read_text("utf-8")
    for sentence in ("내 개인 IP / 주소 (직접 입력)", "이 PC의 주소에서 고르기", "예: 10.12.34.56 또는 pc-name.company.local",
                     "접속 시험", "이 주소로 열어 보기", "무기한 링크 허용", "새 링크의 기본 기한", "기한이 지난 링크", "공유 주소: "):
        assert sentence in settings, sentence
    for sentence in ("주소가 바뀌었습니다", "새 주소로 다시 만들기", "다시 열기(새 기한)", "1일 연장", "1일 줄이기", "날짜로 바꾸기",
                     "이 주소로 열어 보기", "(직접 입력)", "무기한", "직접 정함", "곧 끝납니다", "시간대"):
        assert sentence in dialog, sentence
    for text in (settings, dialog, mode):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|window\.open", text)
    assert 'rel: "noopener noreferrer"' in settings and 'rel: "noopener noreferrer"' in dialog
    assert 'value: "unlimited"' not in dialog, "unlimited is offered only from the server's switch"
