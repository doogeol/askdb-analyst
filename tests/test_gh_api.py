"""Paging, limits, scopes and the ETag cache of the GitHub client (askdb/gh_api.py)."""
import time

import pytest

from askdb import gh_api, gh_http
from askdb.gh_http import GhError
from tests import fake_github as fg


@pytest.fixture
def fake():
    made = []

    def make(*args, **kwargs):
        server, api = fg.serve(*args, **kwargs)
        made.append(server)
        return server, api
    yield make
    for server in made:
        server.close()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(gh_http, "nap", lambda seconds: None)


def client(api, token="tok", budget=None, state=None, stop=None):
    return gh_api.Client(api, token, state if state is not None else {}, budget or gh_api.Budget(), stop)


# --- scopes -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("scopes,expect", [
    (None, "unknown_scopes"), ([], "ok"), (["read:project"], "ok"),
    (["read:org", "read:user", "user:email", "read:discussion", "read:packages", "read:enterprise"], "ok"),
    (["repo"], "write_scopes"), (["public_repo"], "write_scopes"), (["repo:status"], "write_scopes"),
    (["write:org"], "write_scopes"), (["admin:org"], "write_scopes"), (["delete_repo"], "write_scopes"),
    (["workflow"], "write_scopes"), (["gist"], "write_scopes"), (["project"], "write_scopes"), (["user"], "write_scopes"),
    (["notifications"], "write_scopes"), (["codespace"], "write_scopes"), (["read:project", "repo"], "write_scopes"),
    (["something:new"], "write_scopes")])
def test_scope_state_is_an_allow_list(scopes, expect):
    assert gh_api.scope_state(scopes) == expect
    assert gh_api.write_scopes(scopes) == ([s for s in scopes if s not in gh_api.READ_SCOPES] if scopes else [])


def test_the_client_reads_the_scopes_header(fake):
    for header, want in (("repo, read:org", ["repo", "read:org"]), ("", []), (None, None)):
        server, api = fake(scopes=header)
        c = client(api)
        c.one("/repos/acme/app")
        assert c.scopes == want and c.scopes_seen == (header is not None)


# --- paging -------------------------------------------------------------------------------------------------------

def test_pages_follow_link_next_and_guess_the_total(fake):
    server, api = fake(issues=250)
    c = client(api)
    got = list(c.pages("/repos/acme/app/issues", {"state": "all"}))
    assert [len(rows) for rows, _ in got] == [100, 100, 50]
    assert [total for _, total in got] == [300, 300, 300]
    assert all(r["query"]["per_page"] == "100" for r in server.requests)
    assert [r["query"].get("page") for r in server.requests] == [None, "2", "3"]


def test_a_link_to_another_origin_is_refused(fake):
    server, api = fake(issues=150)
    other, _ = fake()
    server.scn.faults.append(lambda req: (200, {"Link": f'<{other.url}/api/v3/x?page=2>; rel="next"', "Content-Type": "application/json"},
                                          "[]") if req["path"].endswith("/issues") else None)
    with pytest.raises(GhError) as caught:
        list(client(api).pages("/repos/acme/app/issues", {}))
    assert caught.value.kind == "redirect" and other.requests == []


def test_a_list_must_be_a_list(fake):
    server, api = fake()
    with pytest.raises(GhError) as caught:
        list(client(api).pages("/repos/acme/app", {}))
    assert caught.value.kind == "bad_answer"


def test_cached_pages_answer_304_without_a_body(fake):
    server, api = fake()
    state = {}
    assert list(client(api, state=state).pages("/repos/acme/app/labels", {}, cached=True))
    c = client(api, state=state)
    assert list(c.pages("/repos/acme/app/labels", {}, cached=True)) == [] and c.unchanged
    assert server.requests[1]["headers"]["if-none-match"] == next(iter(state["etags"].values()))


def test_one_with_cached_returns_none_on_304_and_remembers_the_etag(fake):
    server, api = fake()
    state = {}
    assert client(api, state=state).one("/repos/acme/app/labels", cached=True)
    assert client(api, state=state).one("/repos/acme/app/labels", cached=True) is None
    assert client(api, state=state).one("/repos/acme/app/labels") is not None  # not cached: no If-None-Match
    assert "if-none-match" not in server.requests[2]["headers"]


def test_the_etag_table_is_bounded(fake):
    server, api = fake()
    state = {"etags": {f"k{n}": "x" for n in range(gh_api.MAX_ETAGS)}}
    client(api, state=state).one("/repos/acme/app/labels", cached=True)
    assert len(state["etags"]) == gh_api.MAX_ETAGS and "k0" not in state["etags"]


def test_probe_returns_status_numbers(fake):
    server, api = fake(issues=3)
    server.scn.moved[1] = "/api/v3/repos/acme/other/issues/1"
    del server.scn.data[1]
    server.scn.gone.add(2)
    c = client(api)
    assert [c.probe(f"/repos/acme/app/issues/{n}") for n in (1, 2, 3, 9)] == [301, 410, 200, 404]
    assert server.count(path="/other/") == 0


# --- limits ---------------------------------------------------------------------------------------------------------

def test_rate_bookkeeping_and_reserve(fake):
    server, api = fake()
    server.scn.remaining = 53
    state = {}
    c = client(api, state=state)
    c.one("/repos/acme/app")
    assert state["rate"]["core"] == {"remaining": 52, "reset": server.scn.reset}
    c.one("/repos/acme/app")
    c.one("/repos/acme/app")  # 50 left: the reserve
    with pytest.raises(gh_api.Limited) as caught:
        c.one("/repos/acme/app")
    assert caught.value.until == float(server.scn.reset) and caught.value.reason == "rate"
    assert len(server.requests) == 3


def test_the_reserve_is_forgotten_once_the_reset_time_has_passed(fake):
    server, api = fake()
    state = {"rate": {"core": {"remaining": 1, "reset": int(time.time()) - 5}}}
    client(api, state=state).one("/repos/acme/app")
    assert len(server.requests) == 1


def test_a_limit_answer_becomes_limited(fake):
    server, api = fake()
    server.scn.faults.append(fg.fail(403, 1, {"Retry-After": "3600"}))
    with pytest.raises(gh_api.Limited) as caught:
        client(api).one("/repos/acme/app")
    assert caught.value.until > time.time() + 3000


def test_the_budget_counts_requests_and_time(fake, monkeypatch):
    server, api = fake()
    c = client(api, budget=gh_api.Budget(requests=2))
    c.one("/repos/acme/app")
    c.one("/repos/acme/app")
    with pytest.raises(gh_api.Limited) as caught:
        c.one("/repos/acme/app")
    assert caught.value.until is None and caught.value.reason == "budget" and len(server.requests) == 2
    late = gh_api.Budget(seconds=60)
    late.began -= 100
    with pytest.raises(gh_api.Limited):
        client(api, budget=late).one("/repos/acme/app")


def test_a_pace_is_kept_between_requests(fake, monkeypatch):
    naps = []
    monkeypatch.setattr(gh_http, "nap", naps.append)
    server, api = fake()
    c = client(api)
    c.one("/repos/acme/app")
    c.one("/repos/acme/app")
    c.one("/repos/acme/app")
    assert naps == [gh_api.PACE, gh_api.PACE]


def test_a_stop_flag_ends_the_run_before_a_request(fake):
    server, api = fake()
    with pytest.raises(gh_http.Stopped):
        client(api, stop=lambda: True).one("/repos/acme/app")
    assert server.requests == []


# --- GraphQL --------------------------------------------------------------------------------------------------------------

def test_query_books_the_graphql_rate(fake):
    server, api = fake(projects=[fg.make_project()])
    state = {}
    c = client(api, state=state)
    data = c.query("REPO_PROJECTS", {"owner": "acme", "name": "app"})
    assert data["repository"]["projectsV2"]["nodes"][0]["number"] == 1
    assert state["rate"]["graphql"]["remaining"] == 4990 and state["rate"]["graphql"]["reset"] > 0
    state["rate"]["graphql"] = {"remaining": 10, "reset": int(time.time()) + 100}
    with pytest.raises(gh_api.Limited):
        c.query("REPO_PROJECTS", {"owner": "acme", "name": "app"})
    assert server.count("POST") == 1
