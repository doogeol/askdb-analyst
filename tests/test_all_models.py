"""전체 모델 테스트: the one-model test for every listed model, a few at a time."""
import time

from askdb import backends

from test_scope import client, send


def wait(c, until=lambda s: not s["running"], limit=90):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        state = c.get("/api/settings/test").json()
        if until(state):
            return state
        time.sleep(0.1)
    raise AssertionError(state)


def test_every_listed_model_is_tested_and_the_passing_ones_are_usable(fake_cli, tmp_path):
    with client(tmp_path) as c:
        listed = [m["id"] for m in c.get("/api/models").json()["models"]]
        assert len(listed) > 1
        fake_cli.monkeypatch.setenv("FAKE_BROKEN", listed[0])
        assert send(c, "/api/settings/test/all", {"concurrency": 9}).status_code == 400
        started = send(c, "/api/settings/test/all", {})
        assert (started.status_code, started.json()) == (202, {"total": len(listed)})
        assert send(c, "/api/settings/test", {}).status_code == 409
        done = {m["id"]: m for m in wait(c)["all"]}
        assert done[listed[0]]["state"] == "fail" and done[listed[0]]["reason"]
        assert all(done[i]["state"] == "ok" for i in listed[1:]), done
        # every pass is kept: none was lost to another written beside it, or dropped for being old
        models = {m["id"]: m["proven"] for m in c.get("/api/models").json()["models"]}
        assert models == {i: i != listed[0] for i in listed}


def test_cancel_stops_every_test(fake_cli, tmp_path):
    fake_cli.monkeypatch.setenv("FAKE_DELAY", "30")
    with client(tmp_path) as c:
        assert send(c, "/api/settings/test/all", {"concurrency": 3}).status_code == 202
        wait(c, lambda s: sum(m["state"] == "run" for m in s["all"]) == min(3, len(s["all"])))
        time.sleep(1)
        started = time.monotonic()
        assert send(c, "/api/settings/test/cancel", {}).json() == {"cancelled": True}
        state = wait(c)
        assert time.monotonic() - started < 15
        assert {m["state"] for m in state["all"]} == {"skip"}
        assert not any(m["proven"] for m in c.get("/api/models").json()["models"])
    assert len(backends.load_settings()[0]["proofs"]) == 0
