"""A fake GitHub (REST + GraphQL) on 127.0.0.1 for tests and for a browser check. It never leaves the machine.

    server, api = serve(Scenario(issues=3000, comments=1))   # api: gh_http.Api of the fake (host 127.0.0.1:PORT)
    ...                                                      # a source entry: {"type": "github", "dir": "x",
    server.close()                                           #   "url": server.repo_url} (http is kept for loopback)

`server.requests` lists every request that arrived (method, path, query, headers, body), whatever its
verb, so a test can prove that nothing but GET (and the GraphQL POST of a query) was ever sent.
`server.scn` is the live scenario: change it between runs (`touch`, `add_comment`, `delete`, `faults`...).
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from askdb import gh_http

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def stamp(minutes: float) -> str:
    return (BASE + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Scenario:
    owner: str = "acme"
    repo: str = "app"
    issues: int = 3                 # numbers 1..issues
    pulls: tuple = ()               # of those, the numbers that are pull requests
    comments: int = 0               # comments per issue
    scopes: str | None = None       # X-OAuth-Scopes: None = header absent (fine-grained token); "" = no scope
    token: str | None = None        # when set, only this bearer token is accepted
    etag: bool = True
    remaining: int = 4999
    html: bool = False              # every answer is an HTML page (not GitHub)
    sso: bool = False
    unauthorized: bool = False
    items_page: int = 100           # items per GraphQL page
    projects: list = field(default_factory=list)
    projects_forbidden: bool = False
    forbidden_projects: set = field(default_factory=set)   # project ids whose items cannot be read
    faults: list = field(default_factory=list)             # callables(req) -> None | (status, headers, body)
    reset: int = field(default_factory=lambda: int(time.time()) + 3600)

    def __post_init__(self):
        self.data: dict[int, dict] = {}
        self.moved: dict[int, str] = {}
        self.gone: set[int] = set()
        self.missing: set[int] = set()
        self.comment_list: list[dict] = []
        self.clock = float(self.issues + 10)
        self.labels = [{"name": "bug", "description": "Something broken"}, {"name": "한글", "description": None}]
        self.milestones = [{"number": 1, "title": "v1", "state": "open", "due_on": "2026-06-30T00:00:00Z",
                            "open_issues": 2, "closed_issues": 1, "description": "first"}]
        self.releases = [{"tag_name": "v1.0", "name": "One", "published_at": stamp(5), "prerelease": False,
                          "draft": False, "author": {"login": "amy"}, "body": "notes"}]
        for number in range(1, self.issues + 1):
            self.data[number] = self._make(number)
            for k in range(self.comments):
                self._comment(number, f"comment {k} on {number}", f"u{k % 3}", number + (k + 1) / 100)

    # --- building ---

    def _make(self, number: int) -> dict:
        when = stamp(number)
        item = {"number": number, "title": f"Issue {number}", "state": "open" if number % 4 else "closed",
                "state_reason": None, "body": f"Body of {number}", "user": {"login": "amy"},
                "assignees": [{"login": "bob"}] if number % 2 else [], "labels": [{"name": "bug"}],
                "milestone": {"title": "v1"} if number % 5 == 0 else None, "created_at": when, "updated_at": when,
                "closed_at": None, "comments": 0, "reactions": {"total_count": number % 3},
                "html_url": f"https://example.invalid/{self.owner}/{self.repo}/issues/{number}"}
        if number in self.pulls:
            item["pull_request"] = {"url": "x", "merged_at": None}
        return item

    def _comment(self, number: int, body: str, login: str, minutes: float) -> dict:
        found = {"id": len(self.comment_list) + 1000, "issue_url": f"/repos/{self.owner}/{self.repo}/issues/{number}",
                 "user": {"login": login}, "body": body, "created_at": stamp(minutes), "updated_at": stamp(minutes)}
        self.comment_list.append(found)
        self.data[number]["comments"] += 1
        return found

    def tick(self) -> float:
        self.clock += 1
        return self.clock

    # --- changes a test makes between runs ---

    def touch(self, number: int, **fields) -> None:
        item = self.data[number]
        item.update(fields)
        item["updated_at"] = stamp(self.tick())

    def add_comment(self, number: int, body: str, login: str = "carol") -> dict:
        minutes = self.tick()
        found = self._comment(number, body, login, minutes)
        self.data[number]["updated_at"] = stamp(minutes)
        return found

    def remove_comment(self, comment_id: int) -> None:
        found = next(c for c in self.comment_list if c["id"] == comment_id)
        self.comment_list.remove(found)
        number = int(found["issue_url"].rsplit("/", 1)[1])
        self.data[number]["comments"] -= 1
        self.data[number]["updated_at"] = stamp(self.tick())

    def delete(self, number: int, how: str = "gone") -> None:
        """how: gone (410), missing (404) or moved (301 to another repository)."""
        del self.data[number]
        {"gone": self.gone, "missing": self.missing}.get(how, set()).add(number)
        if how == "moved":
            self.moved[number] = f"/api/v3/repos/{self.owner}/other/issues/{number}"


# --- GraphQL data --------------------------------------------------------------------------------------------------------

def make_project(number: int = 1, title: str = "Roadmap", items: int = 7, owner: str = "acme", repo: str = "app") -> dict:
    """A Projects v2 board with Status, Priority, Iteration, Target date, Size and Notes fields."""
    fields = [
        {"__typename": "ProjectV2Field", "id": "F0", "name": "Title", "dataType": "TITLE"},
        {"__typename": "ProjectV2SingleSelectField", "id": "F1", "name": "Status", "dataType": "SINGLE_SELECT",
         "options": [{"id": "o1", "name": "Todo"}, {"id": "o2", "name": "In Progress"}, {"id": "o3", "name": "Done"}]},
        {"__typename": "ProjectV2SingleSelectField", "id": "F2", "name": "Priority", "dataType": "SINGLE_SELECT",
         "options": [{"id": "p1", "name": "P0"}, {"id": "p2", "name": "Medium"}, {"id": "p3", "name": "Low"}]},
        {"__typename": "ProjectV2IterationField", "id": "F3", "name": "Sprint", "dataType": "ITERATION",
         "configuration": {"iterations": [{"id": "i2", "title": "Sprint 2", "startDate": "2026-03-16", "duration": 14}],
                           "completedIterations": [{"id": "i1", "title": "Sprint 1", "startDate": "2026-03-02", "duration": 14}]}},
        {"__typename": "ProjectV2Field", "id": "F4", "name": "Target date", "dataType": "DATE"},
        {"__typename": "ProjectV2Field", "id": "F5", "name": "Size", "dataType": "NUMBER"},
        {"__typename": "ProjectV2Field", "id": "F6", "name": "Notes", "dataType": "TEXT"},
        {"__typename": "ProjectV2Field", "id": "F7", "name": "Assignees", "dataType": "ASSIGNEES"},
        {"__typename": "ProjectV2Field", "id": "F8", "name": "Labels", "dataType": "LABELS"},
    ]
    nodes = []
    for k in range(items):
        status = ["Todo", "In Progress", "Done"][k % 3]
        values = [
            {"__typename": "ProjectV2ItemFieldSingleSelectValue", "name": status, "field": {"name": "Status"}},
            {"__typename": "ProjectV2ItemFieldSingleSelectValue", "name": ["P0", "Medium", "Low", "Weird"][k % 4],
             "field": {"name": "Priority"}},
            {"__typename": "ProjectV2ItemFieldNumberValue", "number": k + 1, "field": {"name": "Size"}},
            {"__typename": "ProjectV2ItemFieldTextValue", "text": f"note {k}", "field": {"name": "Notes"}},
            {"__typename": "ProjectV2ItemFieldUserValue", "users": {"nodes": [{"login": "bob"}]}, "field": {"name": "Assignees"}},
            {"__typename": "ProjectV2ItemFieldLabelValue", "labels": {"nodes": [{"name": "bug"}]}, "field": {"name": "Labels"}},
        ]
        if k % 2:
            values.append({"__typename": "ProjectV2ItemFieldIterationValue", "title": "Sprint 1", "startDate": "2026-03-02",
                           "duration": 14, "field": {"name": "Sprint"}})
        if k % 3 == 0:
            values.append({"__typename": "ProjectV2ItemFieldDateValue", "date": f"2026-04-{k + 1:02d}",
                           "field": {"name": "Target date"}})
        if k % 4 == 0 and k:
            content = {"__typename": "DraftIssue", "title": f"Draft idea {k}", "body": "later\nmaybe"}
            kind = "DRAFT_ISSUE"
        elif k % 4 == 1:
            content = {"__typename": "PullRequest", "number": k + 1, "title": "A pull", "state": "OPEN",
                       "url": "https://example.invalid/pr/2", "repository": {"nameWithOwner": f"{owner}/{repo}"}}
            kind = "PULL_REQUEST"
        elif k % 4 == 3:
            content = {"__typename": "Issue", "number": 90 + k, "title": f"Elsewhere {k}", "state": "OPEN",
                       "url": "https://example.invalid/o/x/issues/1", "repository": {"nameWithOwner": "other/place"}}
            kind = "ISSUE"
        else:
            content = {"__typename": "Issue", "number": k + 1, "title": f"Issue {k + 1}", "state": "OPEN",
                       "url": "https://example.invalid/i", "repository": {"nameWithOwner": f"{owner}/{repo}"}}
            kind = "ISSUE"
        nodes.append({"id": f"PVTI_{number}_{k}", "type": kind, "isArchived": k == items - 1 and items > 5,
                      "content": content, "fieldValues": {"nodes": [{"__typename": "ProjectV2ItemFieldTextValue"}, *values]}})
    return {"id": f"PVT_{number}", "number": number, "title": title, "shortDescription": "the plan",
            "updatedAt": "2026-03-01T00:00:00Z", "closed": False, "url": f"https://example.invalid/projects/{number}",
            "fields": {"nodes": fields}, "views": {"nodes": [{"name": "Board", "layout": "BOARD_LAYOUT"},
                                                              {"name": "Roadmap", "layout": "ROADMAP_LAYOUT"}]},
            "_items": nodes}


# --- faults a test can add -----------------------------------------------------------------------------------------------

def fail(status: int, times: int | None = 1, headers: dict | None = None, path: str = "", body: str = "{}"):
    """A fault: `times` answers with `status` for paths that contain `path`."""
    left = [times]

    def fault(req):
        if path in req["path"] and (left[0] is None or left[0] > 0):
            if left[0] is not None:
                left[0] -= 1
            return status, headers or {}, body
    return fault


def redirect(url: str, path: str = "/issues", status: int = 302):
    def fault(req):
        if path in req["path"]:
            return status, {"Location": url}, ""
    return fault


# --- the server -------------------------------------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def _go(self):
        server = self.server
        parts = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        req = {"method": self.command, "path": parts.path, "query": {k: v[0] for k, v in parse_qs(parts.query).items()},
               "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body}
        with server.lock:
            server.requests.append(req)
        scn = server.scn
        for fault in list(scn.faults):
            out = fault(req)
            if out:
                return self._reply(*out)
        if scn.html:
            return self._reply(200, {"Content-Type": "text/html"}, "<html>hello</html>", plain=True)
        if scn.unauthorized or (scn.token and req["headers"].get("authorization") != f"Bearer {scn.token}"):
            return self._reply(401, {}, json.dumps({"message": "Bad credentials"}))
        if scn.sso:
            return self._reply(403, {"X-GitHub-SSO": "required; url=https://example.invalid/sso"}, "{}")
        if self.command not in ("GET", "POST"):
            return self._reply(405, {}, "{}")
        if scn.remaining <= 0:
            return self._reply(403, {}, json.dumps({"message": "API rate limit exceeded"}))
        scn.remaining -= 1
        try:
            if self.command == "POST":
                if parts.path != "/api/graphql":
                    return self._reply(404, {}, json.dumps({"message": "Not Found"}))
                return self._graphql(req)
            return self._route(req)
        except KeyError:
            return self._reply(404, {}, json.dumps({"message": "Not Found"}))

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _go

    def _reply(self, status, headers, body, plain=False, resource="core"):
        scn = self.server.scn
        payload = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        if not plain:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("X-GitHub-Request-Id", "FAKE-1")
            self.send_header("X-RateLimit-Limit", "5000")
            self.send_header("X-RateLimit-Remaining", str(max(scn.remaining, 0)))
            self.send_header("X-RateLimit-Reset", str(scn.reset))
            self.send_header("X-RateLimit-Resource", resource)
            if scn.scopes is not None:
                self.send_header("X-OAuth-Scopes", scn.scopes)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if status not in (204, 304) and self.command != "HEAD":
            self.wfile.write(payload)

    def _json(self, data, *, etag_of=None, headers=None):
        scn = self.server.scn
        text = json.dumps(data)
        extra = dict(headers or {})
        if scn.etag and etag_of is not None:
            tag = '"' + format(abs(hash(text)) % (1 << 40), "x") + '"'
            extra["ETag"] = tag
            if self.headers.get("If-None-Match") == tag:
                return self._reply(304, extra, "")
        return self._reply(200, extra, text)

    def _list(self, req, rows, etag=False):
        query = req["query"]
        size = min(int(query.get("per_page", 30)), 100)
        page = int(query.get("page", 1))
        last = max((len(rows) + size - 1) // size, 1)
        chunk = rows[(page - 1) * size: page * size]
        base = f"http://{self.headers['Host']}{req['path']}"
        links = []
        if page < last:
            links.append(f'<{base}?{urlencode({**query, "page": page + 1})}>; rel="next"')
            links.append(f'<{base}?{urlencode({**query, "page": last})}>; rel="last"')
        return self._json(chunk, etag_of=(rows if etag and page == 1 else None),
                          headers={"Link": ", ".join(links)} if links else None)

    def _route(self, req):
        scn = self.server.scn
        prefix = f"/api/v3/repos/{scn.owner}/{scn.repo}"
        path = req["path"]
        if path == prefix:
            return self._json({"id": 4242, "full_name": f"{scn.owner}/{scn.repo}", "private": True})
        if not path.startswith(prefix + "/"):
            raise KeyError(path)
        rest = path[len(prefix) + 1:].split("/")
        if rest == ["labels"]:
            return self._list(req, scn.labels, etag=True)
        if rest == ["milestones"]:
            return self._list(req, scn.milestones, etag=True)
        if rest == ["releases"]:
            return self._list(req, scn.releases, etag=True)
        query = req["query"]
        if rest == ["issues"]:
            rows = [i for i in scn.data.values() if not query.get("since") or i["updated_at"] >= query["since"]]
            rows.sort(key=lambda i: (i["updated_at"], i["number"]), reverse=query.get("direction") == "desc")
            return self._list(req, rows)
        if rest == ["issues", "comments"]:
            rows = [c for c in scn.comment_list if not query.get("since") or c["updated_at"] >= query["since"]]
            rows.sort(key=lambda c: (c["updated_at"], c["id"]), reverse=query.get("direction") == "desc")
            return self._list(req, rows)
        if len(rest) == 2 and rest[0] == "issues":
            number = int(rest[1])
            if number in scn.moved:
                return self._reply(301, {"Location": f"http://{self.headers['Host']}{scn.moved[number]}"}, "")
            if number in scn.gone:
                return self._reply(410, {}, json.dumps({"message": "This issue was deleted"}))
            return self._json(scn.data[number])
        if len(rest) == 3 and rest[0] == "issues" and rest[2] == "comments":
            number = int(rest[1])
            return self._list(req, [c for c in scn.comment_list if c["issue_url"].endswith(f"/{number}")])
        if len(rest) == 2 and rest[0] == "pulls":
            number = int(rest[1])
            if number not in scn.pulls:
                raise KeyError(number)
            return self._json({"number": number, "merged": number % 2 == 0, "merged_at": stamp(number) if number % 2 == 0 else None,
                               "draft": False, "base": {"ref": "main"}, "head": {"ref": f"feature-{number}"}})
        raise KeyError(path)

    def _graphql(self, req):
        scn = self.server.scn
        try:
            sent = json.loads(req["body"])
            text, variables = sent["query"], sent.get("variables") or {}
        except (ValueError, KeyError):
            return self._reply(400, {}, "{}")
        low = text.lower()
        if "mutation" in low or "subscription" in low:  # a test that sees this has found a bug
            return self._reply(400, {}, json.dumps({"errors": [{"message": "writes are refused"}]}))
        limit = {"cost": 1, "remaining": 4990, "resetAt": stamp(60 * 24 * 400)}
        if "query RepoProjects" in text:
            if scn.projects_forbidden:
                return self._reply(200, {}, json.dumps({"data": {"repository": {"projectsV2": None}, "rateLimit": limit},
                                                        "errors": [{"type": "INSUFFICIENT_SCOPES", "message": "needs read:project"}]}),
                                   resource="graphql")
            nodes = [{k: v for k, v in p.items() if k != "_items"} for p in scn.projects]
            return self._reply(200, {}, json.dumps({"data": {"rateLimit": limit,
                                                             "repository": {"projectsV2": {"nodes": nodes}}}}), resource="graphql")
        if "query ProjectItems" in text:
            project = next((p for p in scn.projects if p["id"] == variables.get("id")), None)
            if project is None or project["id"] in scn.forbidden_projects:
                return self._reply(200, {}, json.dumps({"data": {"rateLimit": limit, "node": None},
                                                        "errors": [{"type": "FORBIDDEN", "message": "no access"}]}),
                                   resource="graphql")
            start = int(str(variables.get("after") or "c0")[1:])
            rows = project["_items"][start:start + scn.items_page]
            end = start + len(rows)
            info = {"hasNextPage": end < len(project["_items"]), "endCursor": f"c{end}"}
            return self._reply(200, {}, json.dumps({"data": {"rateLimit": limit, "node": {"items": {
                "pageInfo": info, "nodes": rows}}}}), resource="graphql")
        return self._reply(400, {}, "{}")


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, scn: Scenario):
        super().__init__(("127.0.0.1", 0), Handler)
        self.scn, self.requests, self.lock = scn, [], threading.Lock()
        self.thread = threading.Thread(target=lambda: self.serve_forever(0.02), daemon=True)
        self.thread.start()

    def handle_error(self, request, client_address):  # a client that hangs up (a size cap) is no news
        pass

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    @property
    def repo_url(self) -> str:
        """The `url` of a `github` source entry that points here."""
        return f"{self.url}/{self.scn.owner}/{self.scn.repo}"

    def count(self, method: str | None = None, path: str = "") -> int:
        with self.lock:
            return sum(1 for r in self.requests if (method is None or r["method"] == method) and path in r["path"])

    def paths(self, path: str = "") -> list[str]:
        with self.lock:
            return [r["path"] for r in self.requests if path in r["path"]]

    def clear(self) -> None:
        with self.lock:
            self.requests.clear()

    def close(self) -> None:
        self.shutdown()
        self.server_close()


def serve(scenario: Scenario | None = None, **options) -> tuple[FakeServer, gh_http.Api]:
    """Start a fake GitHub. Returns (server, api): `api` is what the code under test is given."""
    server = FakeServer(scenario or Scenario(**options))
    host = f"127.0.0.1:{server.server_address[1]}"
    return server, gh_http.api_for(host, "http")
