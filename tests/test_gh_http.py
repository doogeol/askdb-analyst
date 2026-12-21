"""The gate: GitHub is only ever read (askdb/gh_http.py). A fake GitHub on loopback; nothing leaves the machine."""
import json
import re
import threading
import time
from pathlib import Path

import pytest

from askdb import gh_http, vault, website
from askdb.gh_http import GhError
from tests import fake_github as fg

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "ghp_TESTTOKEN0123456789abcdefghijklmnop"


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


@pytest.fixture
def sleeps(monkeypatch):
    spent = []
    monkeypatch.setattr(gh_http, "nap", spent.append)
    return spent


def rest(server, path="/repos/acme/app"):
    return server.url + "/api/v3" + path


# --- addresses ---------------------------------------------------------------------------------------------------

def test_api_for_github_com_and_enterprise():
    one = gh_http.api_for("GitHub.com")
    assert (one.host, one.rest, one.graphql) == ("github.com", "https://api.github.com", "https://api.github.com/graphql")
    two = gh_http.api_for("ghe.example.com")
    assert (two.origin, two.rest, two.graphql) == ("https://ghe.example.com", "https://ghe.example.com/api/v3",
                                                   "https://ghe.example.com/api/graphql")
    assert gh_http.api_for("ghe.example.com:8443").rest == "https://ghe.example.com:8443/api/v3"
    assert gh_http.api_for("example.com", "http").origin == "https://example.com"  # plain http only on loopback
    assert gh_http.api_for("127.0.0.1:99", "http").origin == "http://127.0.0.1:99"
    assert gh_http.ref_of(two) == "github:ghe.example.com"


# --- the gate ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "HEAD", "get", "OPTIONS"])
def test_only_get_goes_to_rest(fake, method):
    server, api = fake()
    with pytest.raises(GhError) as caught:
        gh_http.send(method, rest(server), api=api, token=TOKEN)
    assert caught.value.kind == "refused"
    with pytest.raises(GhError):
        gh_http.send(method, rest(server, "/repos/acme/app/issues"), api=api, token=TOKEN, body=b"{}")
    assert server.requests == []


def test_get_with_a_body_is_refused(fake):
    server, api = fake()
    with pytest.raises(GhError):
        gh_http.send("GET", rest(server), api=api, body=b"x")
    with pytest.raises(GhError):
        gh_http.send("GET", rest(server), api=api, body={"a": 1})
    assert server.requests == []


def test_a_hand_made_graphql_post_is_refused(fake):
    server, api = fake()
    for body in (b'{"query": "query { viewer { login } }"}', '{"query": "x"}', {"query": "x"}, None, b""):
        with pytest.raises(GhError) as caught:
            gh_http.send("POST", api.graphql, api=api, token=TOKEN, body=body)
        assert caught.value.kind == "refused"
    with pytest.raises(GhError):  # the body type cannot be made outside graphql()
        gh_http.send("POST", api.graphql, api=api, body=gh_http._Body(b"{}", "REPO_PROJECTS"))
    assert server.requests == []


def test_a_post_to_a_rest_address_is_refused_even_with_a_made_body(fake):
    server, api = fake()
    made = gh_http._Body(b'{"query": "x"}', "REPO_PROJECTS", gh_http._ISSUER)
    for url in (rest(server), api.graphql + "/x", api.rest + "/graphql"):
        with pytest.raises(GhError):
            gh_http.send("POST", url, api=api, body=made)
    with pytest.raises(GhError):  # a made body whose text is not the fixed one
        gh_http.send("POST", api.graphql, api=api, body=made)
    assert server.requests == []


@pytest.mark.parametrize("text", ["mutation { x }", "Mutation{x}", "# mutation\nquery { a }", "query { a } # SUBSCRIPTION",
                                  "query Q { mutations { id } }", "subscription { a }"])
def test_graphql_refuses_writing_texts_wherever_they_stand(fake, monkeypatch, text):
    server, api = fake()
    monkeypatch.setitem(gh_http._TEXTS, "BAD", text)
    with pytest.raises(GhError) as caught:
        gh_http.graphql(api, "BAD", {}, token=TOKEN)
    assert caught.value.kind == "refused"
    assert server.requests == []


def test_graphql_refuses_unknown_names_and_bad_variables(fake):
    server, api = fake()
    for name in ("viewer", "", "repo_projects", None, "REPO_PROJECTS; mutation"):
        with pytest.raises(GhError):
            gh_http.graphql(api, name, {}, token=None)
    with pytest.raises(GhError):
        gh_http.graphql(api, "REPO_PROJECTS", "not a dict", token=None)
    assert server.requests == []


def test_the_query_registry_is_frozen_and_read_only():
    with pytest.raises(TypeError):
        gh_http.QUERIES["MUTATE"] = "mutation { x }"
    with pytest.raises(TypeError):
        del gh_http.QUERIES["REPO_PROJECTS"]
    assert set(gh_http.QUERIES) == {"REPO_PROJECTS", "PROJECT_ITEMS"}
    for text in gh_http.QUERIES.values():
        assert not re.search("mutation|subscription", text, re.I)
        assert text.lstrip().startswith("query ")


def test_graphql_sends_the_fixed_text_and_user_values_only_as_variables(fake):
    server, api = fake(projects=[fg.make_project()])
    hostile = 'x") { id } } mutation { deleteRepo }'
    gh_http.graphql(api, "REPO_PROJECTS", {"owner": hostile, "name": "app"}, token=TOKEN)
    sent = server.requests[0]
    body = json.loads(sent["body"])
    assert body["query"] == gh_http.QUERIES["REPO_PROJECTS"]
    assert body["variables"]["owner"] == hostile
    assert sent["method"] == "POST" and sent["path"] == "/api/graphql"
    assert sent["headers"]["authorization"] == f"Bearer {TOKEN}"


def test_graphql_errors_become_errors(fake):
    server, api = fake(projects=[fg.make_project()], projects_forbidden=True)
    with pytest.raises(GhError) as caught:
        gh_http.graphql(api, "REPO_PROJECTS", {"owner": "acme", "name": "app"}, token=TOKEN)
    assert caught.value.kind == "forbidden"


def test_get_checks_the_path():
    api = gh_http.api_for("github.com")
    for path in ("repos/a/b", "/repos/a/b?x=1", "/repos/a#b"):
        with pytest.raises(GhError):
            gh_http.get(api, path)


def test_only_addresses_of_the_api_are_asked(fake):
    server, api = fake()
    for url in ("http://127.0.0.1:1/api/v3/repos", server.url + "/other", "https://api.github.com/repos",
                server.url + "/api/v3x/repos", server.url.replace("http://", "http://u:p@") + "/api/v3/repos"):
        with pytest.raises(GhError):
            gh_http.send("GET", url, api=api)
    assert server.requests == []


def test_https_is_required_except_on_loopback(fake):
    api = gh_http.Api("example.com", "http://example.com", "http://example.com/api/v3", "http://example.com/api/graphql")
    with pytest.raises(GhError) as caught:
        gh_http.send("GET", "http://example.com/api/v3/repos/a/b", api=api, token=TOKEN)
    assert caught.value.kind == "refused" and "https" in caught.value.message
    server, loopback = fake()
    assert gh_http.get(loopback, "/repos/acme/app").status == 200


# --- redirects --------------------------------------------------------------------------------------------------------

def test_an_off_origin_redirect_is_refused_and_the_other_server_sees_nothing(fake):
    server, api = fake()
    other, _ = fake()
    server.scn.faults.append(fg.redirect(other.url + "/steal", path="/repos"))
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app", token=TOKEN)
    assert caught.value.kind == "redirect"
    assert other.requests == []
    assert server.requests[0]["headers"]["authorization"] == f"Bearer {TOKEN}"


def test_a_same_origin_redirect_is_followed_and_the_fourth_hop_refused(fake):
    server, api = fake()
    server.scn.faults.append(fg.redirect(server.url + "/api/v3/repos/acme/app", path="/hop1", status=301))
    assert gh_http.get(api, "/hop1").status == 200
    hops = {n: fg.redirect(f"{server.url}/api/v3/hop{n + 1}", path=f"/hop{n}", status=302) for n in (2, 3, 4)}
    server.scn.faults += list(hops.values())
    server.scn.faults.append(fg.redirect(server.url + "/api/v3/repos/acme/app", path="/hop5", status=302))
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/hop2")  # hop2 -> hop3 -> hop4 -> hop5 -> (4th redirect)
    assert caught.value.kind == "redirect"


def test_follow_false_returns_the_redirect(fake):
    server, api = fake()
    server.scn.moved[5] = "/api/v3/repos/acme/other/issues/5"
    server.scn.data[5] = {}
    reply = gh_http.get(api, "/repos/acme/app/issues/5", follow=False)
    assert reply.status == 301 and "location" in reply.headers


# --- status codes, limits, retries --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("scenario,kind", [({"unauthorized": True}, "auth"), ({"sso": True}, "sso")])
def test_auth_and_sso(fake, scenario, kind):
    server, api = fake(**scenario)
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app", token=TOKEN)
    assert caught.value.kind == kind


def test_not_found_and_gone_and_html(fake):
    server, api = fake()
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/none")
    assert caught.value.kind == "not_found" and "x-github-request-id" in caught.value.headers
    server.scn.gone.add(3)
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app/issues/3")
    assert caught.value.kind == "gone"
    html, api2 = fake(html=True)
    with pytest.raises(GhError) as caught:
        gh_http.get(api2, "/repos/acme/app")
    assert caught.value.kind == "bad_answer"


def test_a_secondary_limit_with_a_short_retry_after_is_waited_for_once(fake, sleeps):
    server, api = fake()
    server.scn.faults.append(fg.fail(403, 1, {"Retry-After": "2"}))
    assert gh_http.get(api, "/repos/acme/app").status == 200
    assert sum(sleeps) == pytest.approx(2) and len(server.requests) == 2


def test_a_long_retry_after_or_an_empty_budget_is_a_limit_with_a_time(fake, sleeps):
    server, api = fake()
    server.scn.faults.append(fg.fail(403, 1, {"Retry-After": "3600"}))
    before = time.time()
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app")
    assert caught.value.kind == "rate_limited" and before + 3500 < caught.value.until < before + 3700
    assert sleeps == []
    server.scn.faults.clear()
    server.scn.faults.append(fg.fail(403, 1, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1999999999"}))
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app")
    assert caught.value.kind == "rate_limited" and caught.value.until == 1999999999.0
    server.scn.faults.append(fg.fail(429, 1, {}, body='{"message": "secondary rate limit"}'))
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app")
    assert caught.value.kind == "rate_limited"


def test_server_errors_are_retried_three_times_then_ok(fake, sleeps):
    server, api = fake()
    server.scn.faults.append(fg.fail(500, 3))
    assert gh_http.get(api, "/repos/acme/app").status == 200
    assert sum(sleeps) == pytest.approx(2 + 8 + 30) and len(server.requests) == 4


def test_server_errors_forever_end_as_network(fake, sleeps):
    server, api = fake()
    server.scn.faults.append(fg.fail(502, None))
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app")
    assert caught.value.kind == "network" and len(server.requests) == 4


def test_a_dead_port_is_a_network_error_with_no_detail_of_the_address(sleeps):
    api = gh_http.api_for("127.0.0.1:1", "http")
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/a/b", token=TOKEN)
    assert caught.value.kind == "network" and TOKEN not in caught.value.message
    assert sum(sleeps) == pytest.approx(40)


def test_the_stop_flag_ends_a_wait_within_a_second():
    began = time.monotonic()
    with pytest.raises(gh_http.Stopped):
        gh_http.wait(60, stop=lambda: time.monotonic() - began > 0.3)
    assert time.monotonic() - began < 1.5
    flag = threading.Event()
    flag.set()
    with pytest.raises(gh_http.Stopped):
        gh_http.wait(5, stop=flag)


def test_the_stop_flag_is_checked_before_a_request(fake):
    server, api = fake()
    with pytest.raises(gh_http.Stopped):
        gh_http.get(api, "/repos/acme/app", stop=lambda: True)
    assert server.requests == []


def test_a_response_over_eight_megabytes_is_refused(fake):
    server, api = fake()
    server.scn.faults.append(fg.fail(200, 1, {"Content-Type": "application/json"}, body="[" + "1," * (5 * 1024 * 1024) + "1]"))
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app")
    assert caught.value.kind == "too_large"


def test_gzip_answers_are_unpacked_and_a_bomb_is_refused(fake):
    import gzip

    server, api = fake()
    packed = gzip.compress(json.dumps({"ok": "한글"}).encode())
    server.scn.faults.append(fg.fail(200, 1, {"Content-Encoding": "gzip", "Content-Type": "application/json"}, body=packed))
    assert gh_http.get(api, "/repos/acme/app").data == {"ok": "한글"}
    bomb = gzip.compress(b"[" + b"0," * (6 * 1024 * 1024) + b"0]")
    assert len(bomb) < 100_000
    server.scn.faults.append(fg.fail(200, 1, {"Content-Encoding": "gzip", "Content-Type": "application/json"}, body=bomb))
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app")
    assert caught.value.kind == "too_large"


def test_etag_gets_a_304(fake):
    server, api = fake()
    first = gh_http.get(api, "/repos/acme/app/labels")
    again = gh_http.get(api, "/repos/acme/app/labels", etag=first.headers["etag"])
    assert again.status == 304 and again.data is None
    assert server.requests[1]["headers"]["if-none-match"] == first.headers["etag"]


def test_headers_sent(fake):
    server, api = fake()
    gh_http.get(api, "/repos/acme/app")
    gh_http.get(api, "/repos/acme/app", token=TOKEN)
    plain, with_token = (r["headers"] for r in server.requests)
    assert "authorization" not in plain and with_token["authorization"] == f"Bearer {TOKEN}"
    assert plain["accept"] == "application/vnd.github+json" and plain["x-github-api-version"] == "2022-11-28"
    assert plain["user-agent"] == "askdb"


# --- proxy and TLS --------------------------------------------------------------------------------------------------------------

def test_the_proxy_and_the_tls_context_of_website_are_used(monkeypatch, sleeps):
    api = gh_http.api_for("ghe.example.com")
    seen = []
    proxy = website.Proxy("proxy.local", 3128)
    built = []

    class Tunnel:
        def __init__(self, host, port, given, context):
            seen.append((host, port, given, context))

        def connect(self):
            raise OSError("no route")

    context = object()
    monkeypatch.setattr(gh_http, "_context", None)
    monkeypatch.setattr(website, "tls_context", lambda: built.append(1) or context)
    monkeypatch.setattr(website, "proxy_for", lambda scheme, host, port: proxy)
    monkeypatch.setattr(website, "Tunneled", Tunnel)
    monkeypatch.setattr(website, "Pinned", lambda *a: pytest.fail("the proxy must be used"))
    for _ in range(2):
        with pytest.raises(GhError) as caught:
            gh_http.get(api, "/repos/a/b", token=TOKEN)
        assert caught.value.kind == "network"
    assert seen and all(s == ("ghe.example.com", 443, proxy, context) for s in seen)
    assert built == [1]  # built once for the process


def test_without_a_proxy_the_checked_address_is_used(monkeypatch, sleeps):
    api = gh_http.api_for("github.com")
    seen = []

    class Direct:
        def __init__(self, host, port, ip, context):
            seen.append((host, port, ip, context))

        def connect(self):
            raise OSError("no route")

    monkeypatch.setattr(gh_http, "_context", None)
    monkeypatch.setattr(website, "tls_context", lambda: "ctx")
    monkeypatch.setattr(website, "proxy_for", lambda *a: None)
    monkeypatch.setattr(website, "Pinned", Direct)
    monkeypatch.setattr(website, "lookup", lambda host, port: ["140.82.112.5"])
    with pytest.raises(GhError):
        gh_http.get(api, "/repos/a/b")
    assert seen[0] == ("api.github.com", 443, "140.82.112.5", "ctx")  # the checked address, the name for Host and TLS


# --- secrets in texts ---------------------------------------------------------------------------------------------------------------

def test_an_error_text_never_holds_the_token(fake):
    vault.remember(TOKEN)
    error = GhError("network", f"x {TOKEN} y {vault.forms(TOKEN) and sorted(vault.forms(TOKEN))[0]}")
    for form in vault.forms(TOKEN):
        assert form not in error.message
    server, api = fake(unauthorized=True)
    with pytest.raises(GhError) as caught:
        gh_http.get(api, "/repos/acme/app", token=TOKEN)
    assert TOKEN not in str(caught.value)


# --- static ---------------------------------------------------------------------------------------------------------------------------

def test_only_gh_http_touches_the_network_modules():
    pattern = re.compile(r"^\s*(?:import\s+(?:socket|ssl|http\.client|urllib\.request|subprocess)\b|"
                         r"from\s+(?:socket|http\.client|urllib\.request|subprocess)\s+import|"
                         r"from\s+urllib\s+import\s+[^\n]*request|from\s+\.\s+import\s+[^\n]*\bwebsite\b|"
                         r"from\s+\.website\s+import)", re.M)
    names = [p for p in (ROOT / "askdb").glob("gh_*.py") if p.name != "gh_http.py"]
    names += [ROOT / "askdb" / "github_sync.py", ROOT / "askdb" / "web_github.py"]
    names = [p for p in names if p.exists()]
    assert len(names) >= 4
    for path in names:
        assert not pattern.search(path.read_text(encoding="utf-8")), path.name
    assert pattern.search((ROOT / "askdb" / "gh_http.py").read_text(encoding="utf-8"))


def test_no_gh_module_names_a_writing_verb():
    for path in list((ROOT / "askdb").glob("gh_*.py")) + [ROOT / "askdb" / "github_sync.py"]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"""["'](?:PATCH|PUT|DELETE)["']""", text, re.I), path.name
        assert not re.search(r"import requests|urlopen", text)
