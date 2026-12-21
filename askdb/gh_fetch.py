"""One fetch of a repository's issues, pull requests, comments, releases and Projects (v2) into documents.

Reads only (everything goes through `gh_api.Client`). The state in `state.json` lets any stop resume:
the issue cursor is saved after every page, a finished full pass is what allows deletions, and the
documents are rendered from the local copies whatever way the run ends.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import gh_render, vault
from .gh_api import Client, Limited, scope_state
from .gh_http import GhError, Stopped, seg

VERSION = 1
OVERLAP = timedelta(minutes=5)
FULL_AGE = timedelta(days=7)
MAX_CHECKS = 50          # moved or deleted issues looked up per run
MAX_RECONCILE = 30       # issues whose comments are listed again because the count differs
MAX_ITEMS = 2000         # per project
MAX_PROJECTS = 20
MAX_RELEASES_PAGES = 3
BODY_KEEP, COMMENT_KEEP = 1_000_000, 200_000
TYPES = {"ProjectV2ItemFieldSingleSelectValue": "single", "ProjectV2ItemFieldTextValue": "text",
         "ProjectV2ItemFieldNumberValue": "number", "ProjectV2ItemFieldDateValue": "date",
         "ProjectV2ItemFieldIterationValue": "iteration", "ProjectV2ItemFieldUserValue": "users",
         "ProjectV2ItemFieldLabelValue": "labels", "ProjectV2ItemFieldMilestoneValue": "milestone",
         "ProjectV2ItemFieldRepositoryValue": "repo"}
DATA_TYPES = {"TEXT": "text", "NUMBER": "number", "DATE": "date", "ASSIGNEES": "users", "LABELS": "labels",
              "MILESTONE": "milestone", "REPOSITORY": "repo", "TITLE": "title"}


@dataclass(frozen=True)
class Target:
    host: str
    owner: str
    repo: str
    api: object
    ref: str


@dataclass
class Result:
    complete: bool = True
    counts: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)
    scopes: list | None = None
    scope: str | None = None     # ok | write_scopes | unknown_scopes (only judged for a token, after the first answer)
    limited_until: float | None = None
    stopped: bool = False
    changed: bool = False

    @property
    def error(self) -> dict | None:
        return self.errors[0] if self.errors else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


# --- state and files ---------------------------------------------------------------------------------------------

def fresh_state() -> dict:
    return {"version": VERSION, "repo": {}, "settings": {},
            "issues": {"since": None, "full": {"started": None, "seen": [], "done_at": None, "check": []},
                       "items": {}},
            "comments": {"since": None}, "projects": {}, "etags": {}, "rate": {}, "limited_until": None,
            "last": {}, "counts": {}, "pending": [], "errors": []}


def load_state(cache: Path) -> dict:
    try:
        data = json.loads((cache / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return fresh_state()
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return fresh_state()
    base = fresh_state()
    base.update({k: v for k, v in data.items() if k in base})
    if not all(isinstance(base[k], dict) for k in ("repo", "settings", "issues", "comments", "projects", "etags", "rate",
                                                    "last", "counts")) or not isinstance(base["pending"], list):
        return fresh_state()
    if not isinstance(base["issues"].get("items"), dict) or not isinstance(base["issues"].get("full"), dict):
        return fresh_state()
    return base


def save_state(cache: Path, state: dict) -> None:
    gh_render.write_if_changed(cache / "state.json", json.dumps(state, ensure_ascii=False, sort_keys=True, indent=1))


def _inside(base: Path, rel: str) -> Path:
    """`base / rel`, which must stay inside `base` (every name here is made of integers and slugs; this is the
    second lock)."""
    path = (base / rel)
    if not path.resolve().is_relative_to(base.resolve()):
        raise OSError("경로가 작업 폴더 밖입니다")
    return path


def _put(cache: Path, rel: str, data) -> None:
    gh_render.write_if_changed(_inside(cache, rel), json.dumps(data, ensure_ascii=False, sort_keys=True,
                                                                separators=(",", ":")))


def _get(cache: Path, rel: str, default=None):
    try:
        return json.loads(_inside(cache, rel).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return default


# --- shaping what the API sent ------------------------------------------------------------------------------------

def _login(user) -> str | None:
    return user.get("login") if isinstance(user, dict) and isinstance(user.get("login"), str) else None


def _trim_issue(raw: dict, kind: str) -> dict:
    labels = [x.get("name") if isinstance(x, dict) else x for x in raw.get("labels") or []]
    reactions = raw.get("reactions")
    return {"kind": kind, "number": int(raw["number"]), "title": str(raw.get("title") or ""),
            "state": raw.get("state"), "state_reason": raw.get("state_reason"),
            "body": str(raw.get("body") or "")[:BODY_KEEP], "author": _login(raw.get("user")),
            "assignees": [x for x in (_login(a) for a in raw.get("assignees") or []) if x],
            "labels": [str(x) for x in labels if x],
            "milestone": raw["milestone"].get("title") if isinstance(raw.get("milestone"), dict) else None,
            "created": raw.get("created_at"), "updated": raw.get("updated_at"), "closed": raw.get("closed_at"),
            "comments": int(raw.get("comments") or 0),
            "reactions": int(reactions.get("total_count") or 0) if isinstance(reactions, dict) else 0,
            "url": raw.get("html_url")}


def _trim_comment(raw: dict) -> dict:
    return {"id": int(raw["id"]), "author": _login(raw.get("user")), "created": raw.get("created_at"),
            "updated": raw.get("updated_at"), "body": str(raw.get("body") or "")[:COMMENT_KEEP]}


def _summary(issue: dict, file: str) -> dict:
    return {"kind": issue["kind"], "number": issue["number"], "title": issue["title"], "state": issue["state"],
            "merged": bool(issue.get("merged")), "assignees": issue["assignees"], "labels": issue["labels"],
            "milestone": issue["milestone"], "updated": issue["updated"], "file": file}


def _project_meta(node: dict) -> dict:
    fields = []
    for f in (node.get("fields") or {}).get("nodes") or []:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        kind = f.get("__typename")
        if kind == "ProjectV2SingleSelectField":
            fields.append({"name": f["name"], "type": "single",
                           "options": [o["name"] for o in f.get("options") or [] if isinstance(o, dict) and o.get("name")]})
        elif kind == "ProjectV2IterationField":
            config = f.get("configuration") or {}
            rows = [i for k in ("completedIterations", "iterations") for i in config.get(k) or [] if isinstance(i, dict)]
            rows.sort(key=lambda i: str(i.get("startDate") or ""))
            fields.append({"name": f["name"], "type": "iteration",
                           "iterations": [{"title": i.get("title"), "start": i.get("startDate"),
                                           "days": i.get("duration")} for i in rows]})
        else:
            fields.append({"name": f["name"], "type": DATA_TYPES.get(f.get("dataType"), "other")})
    return {"id": node["id"], "number": int(node["number"]), "title": str(node.get("title") or ""),
            "description": str(node.get("shortDescription") or ""), "url": node.get("url"),
            "updated": node.get("updatedAt"), "closed": bool(node.get("closed")), "fields": fields,
            "views": [{"name": v.get("name"), "layout": v.get("layout")}
                      for v in (node.get("views") or {}).get("nodes") or [] if isinstance(v, dict)]}


def _project_item(node: dict, here: str) -> dict:
    content = node.get("content") if isinstance(node.get("content"), dict) else {}
    kind = {"Issue": "issue", "PullRequest": "pull", "DraftIssue": "draft"}.get(content.get("__typename"), "redacted")
    repo = (content.get("repository") or {}).get("nameWithOwner") if isinstance(content.get("repository"), dict) else None
    item = {"kind": kind, "number": content.get("number") if type(content.get("number")) is int else None,
            "title": str(content.get("title") or ""), "state": str(content.get("state") or "").lower(),
            "url": content.get("url"), "repo": repo, "local": bool(repo) and repo.casefold() == here.casefold(),
            "body": str(content.get("body") or "")[:2000] if kind == "draft" else "",
            "archived": bool(node.get("isArchived")), "values": {}}
    for value in (node.get("fieldValues") or {}).get("nodes") or []:
        if not isinstance(value, dict):
            continue
        kind_v = TYPES.get(value.get("__typename"))
        name = (value.get("field") or {}).get("name") if isinstance(value.get("field"), dict) else None
        if not kind_v or not name:
            continue
        if kind_v == "single":
            got = value.get("name")
        elif kind_v == "text":
            got = value.get("text")
        elif kind_v == "number":
            got = value.get("number")
        elif kind_v == "date":
            got = value.get("date")
        elif kind_v == "iteration":
            got = {"title": value.get("title"), "start": value.get("startDate"), "days": value.get("duration")}
        elif kind_v == "users":
            got = [x.get("login") for x in (value.get("users") or {}).get("nodes") or [] if isinstance(x, dict)]
        elif kind_v == "labels":
            got = [x.get("name") for x in (value.get("labels") or {}).get("nodes") or [] if isinstance(x, dict)]
        elif kind_v == "milestone":
            got = (value.get("milestone") or {}).get("title") if isinstance(value.get("milestone"), dict) else None
        else:
            got = (value.get("repository") or {}).get("nameWithOwner") if isinstance(value.get("repository"), dict) else None
        item["values"][name] = {"t": kind_v, "v": got}
    return item


# --- the run -----------------------------------------------------------------------------------------------------------

class _Run:
    def __init__(self, client: Client, target: Target, settings: dict, cache: Path, progress, write_ok: bool,
                 full: bool):
        self.client, self.target, self.settings, self.cache = client, target, settings, cache
        self.progress, self.write_ok, self.force_full = progress, write_ok, full
        self.state = client.state
        self.res = Result()
        self.started = False   # the repository answered and the token is acceptable: only then is anything written
        self.pending = set(int(n) for n in self.state.get("pending") or [])
        self.touched: set[int] = set()
        self.base = f"/repos/{seg(target.owner)}/{seg(target.repo)}"
        self.here = f"{target.owner}/{target.repo}"
        self.items: dict = self.state["issues"]["items"]
        self.kinds = {k for k, on in (("issue", settings.get("issues")), ("pull", settings.get("pulls"))) if on}

    def say(self, phase: str, done: int, total: int | None) -> None:
        if self.progress:
            self.progress({"phase": phase, "done": done, "total": total})

    def save(self) -> None:
        self.state["pending"] = sorted(self.pending)
        save_state(self.cache, self.state)

    def soft(self, label: str, call):
        """A part that may be refused (a token without the right) must not stop the others."""
        try:
            return call()
        except GhError as exc:
            if exc.kind in ("not_found", "forbidden"):
                self.res.errors.append({"kind": exc.kind, "text": f"{label}: {exc.message}"})
                return None
            raise

    # --- steps ---

    def start(self) -> bool:
        state, client = self.state, self.client
        try:
            repo = client.one(self.base)
        except GhError as exc:
            if exc.kind == "not_found" and "x-github-request-id" not in exc.headers:
                raise GhError("bad_answer") from None
            raise
        if not isinstance(repo, dict) or "full_name" not in repo:
            raise GhError("bad_answer")
        state["repo"] = {"host": self.target.host, "owner": self.target.owner, "name": self.target.repo,
                         "id": repo.get("id")}
        self.res.scopes = client.scopes
        if client.token:
            self.res.scope = scope_state(client.scopes)
            if self.res.scope == "write_scopes" and not self.write_ok:
                self.res.errors.append({"kind": "write_scopes", "text": "이 토큰은 쓰기 권한이 있습니다. 읽기 전용 토큰을 쓰세요."})
                self.res.complete = False
                return False
        self.started = True
        return True

    def reset_if_needed(self) -> None:
        state = self.state
        issues = state["issues"]
        full = issues["full"]
        changed = state.get("settings") != self.settings
        old = _parse(full.get("done_at"))
        stale = bool(old and _now() - old > FULL_AGE)
        if changed or self.force_full or stale or not full.get("started"):
            issues["since"], state["comments"]["since"] = None, None
            issues["full"] = {"started": _iso(_now()), "seen": [], "done_at": None, "check": []}
        if changed:
            for number, info in list(self.items.items()):  # a kind that was switched off is not kept
                if info.get("kind") not in self.kinds:
                    del self.items[number]
                    gh_render.remove(_inside(self.cache, f"raw/issues/{int(number)}.json"))
            state["settings"] = dict(self.settings)

    def meta(self) -> None:
        meta = _get(self.cache, "raw/meta.json", {}) or {}
        client, base = self.client, self.base

        def listing(key, path, params, shape, pages=None):
            def call():
                out = []
                for count, (page, _) in enumerate(client.pages(path, params, cached=True), 1):
                    out += [shape(x) for x in page if isinstance(x, dict)]
                    if pages and count >= pages:
                        break
                if not client.unchanged:
                    meta[key] = out
            self.soft(key, call)
        if self.kinds:
            listing("labels", f"{base}/labels", {}, lambda x: {"name": x.get("name"), "description": x.get("description")})
            listing("milestones", f"{base}/milestones", {"state": "all"}, lambda m: {
                "number": m.get("number"), "title": m.get("title"), "state": m.get("state"), "due": m.get("due_on"),
                "open": m.get("open_issues"), "closed": m.get("closed_issues"), "description": m.get("description")})
        if self.settings.get("releases"):
            listing("releases", f"{base}/releases", {}, lambda r: {
                "tag": r.get("tag_name"), "name": r.get("name"), "published": r.get("published_at"),
                "prerelease": bool(r.get("prerelease")), "draft": bool(r.get("draft")), "author": _login(r.get("author")),
                "body": str(r.get("body") or "")[:20000]}, MAX_RELEASES_PAGES)
        _put(self.cache, "raw/meta.json", meta)

    def issues(self) -> None:
        if not self.kinds:
            return
        state, client, budget = self.state, self.client, self.client.budget
        pass_ = state["issues"]
        full = pass_["full"]
        seen = set(full.get("seen") or [])
        params = {"state": "all", "sort": "updated", "direction": "asc"}
        if pass_["since"]:
            when = _parse(pass_["since"])
            if when:
                params["since"] = _iso(when - OVERLAP)
        for page, total in client.pages(f"{self.base}/issues", params):
            for raw in page:
                if not isinstance(raw, dict) or type(raw.get("number")) is not int:
                    continue
                kind = "pull" if "pull_request" in raw else "issue"
                if kind not in self.kinds:
                    continue
                if not budget.room("issues"):
                    raise Limited(None, "budget")
                budget.issues_done += 1
                self.take(raw, kind)
                if not full.get("done_at"):
                    seen.add(raw["number"])
            if page and isinstance(page[-1], dict) and page[-1].get("updated_at"):
                pass_["since"] = page[-1]["updated_at"]
            full["seen"] = sorted(seen) if not full.get("done_at") else []
            self.save()
            self.say("issues", budget.issues_done, total)
        if not full.get("done_at"):  # a pass that ended is a full pass: what it did not meet may be gone
            full["done_at"] = _iso(_now())
            full["check"] = sorted(int(n) for n, i in self.items.items() if i.get("kind") in self.kinds and int(n) not in seen)
            full["seen"] = []
            self.save()

    def take(self, raw: dict, kind: str) -> None:
        number = raw["number"]
        issue = _trim_issue(raw, kind)
        old = _get(self.cache, f"raw/issues/{number}.json", {}) or {}
        comments = old.get("comments") if isinstance(old.get("comments"), list) else []
        if kind == "pull":
            before = old.get("issue") or {}
            if before.get("updated") == issue["updated"] and "base" in before:
                issue.update({k: before.get(k) for k in ("merged", "draft", "base", "head", "merged_at")})
            else:
                detail = self.soft(f"PR #{number}", lambda: self.client.one(f"{self.base}/pulls/{number}"))
                if isinstance(detail, dict):
                    issue.update({"merged": bool(detail.get("merged") or detail.get("merged_at")),
                                  "draft": bool(detail.get("draft")),
                                  "base": (detail.get("base") or {}).get("ref"), "head": (detail.get("head") or {}).get("ref"),
                                  "merged_at": detail.get("merged_at")})
                else:
                    issue.update({"merged": bool((raw.get("pull_request") or {}).get("merged_at")), "draft": False,
                                  "base": None, "head": None, "merged_at": (raw.get("pull_request") or {}).get("merged_at")})
        elif kind == "issue":
            issue["merged"] = False
        _put(self.cache, f"raw/issues/{number}.json", {"issue": issue, "comments": comments})
        file = gh_render.issue_file(kind, number, issue["title"])
        self.items[str(number)] = _summary(issue, file)
        self.pending.add(number)
        self.touched.add(number)

    def comments(self) -> None:
        if not (self.kinds and self.settings.get("comments")):
            return
        state, client, budget = self.state, self.client, self.client.budget
        params = {"sort": "updated", "direction": "asc"}
        if state["comments"]["since"]:
            when = _parse(state["comments"]["since"])
            if when:
                params["since"] = _iso(when - OVERLAP)
        for page, total in client.pages(f"{self.base}/issues/comments", params):
            grouped: dict[int, list] = {}
            for raw in page:
                try:
                    number = int(str(raw["issue_url"]).rstrip("/").rsplit("/", 1)[1])
                    mine = _trim_comment(raw)
                except (KeyError, ValueError, IndexError, TypeError):
                    continue
                if str(number) not in self.items:  # an issue that is unknown or switched off
                    continue
                if not budget.room("comments"):
                    raise Limited(None, "budget")
                budget.comments_done += 1
                grouped.setdefault(number, []).append(mine)
            for number, fresh in grouped.items():
                self.merge_comments(number, fresh)
            if page and isinstance(page[-1], dict) and page[-1].get("updated_at"):
                state["comments"]["since"] = page[-1]["updated_at"]
            self.save()
            self.say("comments", budget.comments_done, total)
        self.reconcile()

    def merge_comments(self, number: int, fresh: list, replace: bool = False) -> None:
        record = _get(self.cache, f"raw/issues/{number}.json", None)
        if not isinstance(record, dict) or not isinstance(record.get("issue"), dict):
            return
        by_id = {} if replace else {c["id"]: c for c in record.get("comments") or [] if isinstance(c, dict) and "id" in c}
        by_id.update({c["id"]: c for c in fresh})
        record["comments"] = sorted(by_id.values(), key=lambda c: (str(c.get("created") or ""), c["id"]))
        _put(self.cache, f"raw/issues/{number}.json", record)
        self.pending.add(number)

    def reconcile(self) -> None:
        """A comment that was deleted leaves no trace in the updated list: the count of the issue says so."""
        done = 0
        for number in sorted(self.touched):
            record = _get(self.cache, f"raw/issues/{number}.json", None)
            if not isinstance(record, dict):
                continue
            want, have = int((record.get("issue") or {}).get("comments") or 0), len(record.get("comments") or [])
            if want == have:
                continue
            if want == 0:
                self.merge_comments(number, [], replace=True)
            elif done < MAX_RECONCILE:
                done += 1
                got = []
                for page, _ in self.client.pages(f"{self.base}/issues/{number}/comments", {}):
                    got += [_trim_comment(c) for c in page if isinstance(c, dict) and "id" in c]
                self.merge_comments(number, got, replace=True)
        self.save()

    def deletions(self) -> None:
        full = self.state["issues"]["full"]
        check = [int(n) for n in full.get("check") or []]
        if not full.get("done_at") or not check:
            return
        for number in check[:MAX_CHECKS]:
            try:
                status = self.client.probe(f"{self.base}/issues/{number}")
            except GhError as exc:
                if exc.kind in ("forbidden", "bad_answer"):
                    status = 200
                else:
                    raise
            if status in (301, 404, 410):  # moved to another repository, or deleted
                self.items.pop(str(number), None)
                gh_render.remove(_inside(self.cache, f"raw/issues/{number}.json"))
                self.pending.discard(number)
            full["check"] = [n for n in full["check"] if n != number]
            self.save()

    def projects(self) -> None:
        if not (self.settings.get("projects") and self.client.token):
            return
        state, client = self.state, self.client
        try:
            data = client.query("REPO_PROJECTS", {"owner": self.target.owner, "name": self.target.repo})
        except GhError as exc:
            if exc.kind in ("forbidden", "not_found"):
                self.res.errors.append({"kind": "project", "text": "프로젝트를 읽을 권한이 없습니다 (토큰에 프로젝트 읽기 권한이 필요합니다)."})
                return
            raise
        nodes = ((data.get("repository") or {}).get("projectsV2") or {}).get("nodes") if isinstance(data.get("repository"), dict) else None
        if nodes is None:
            self.res.errors.append({"kind": "project", "text": "프로젝트를 읽을 권한이 없습니다 (토큰에 프로젝트 읽기 권한이 필요합니다)."})
            return
        listed = set()
        for node in nodes[:MAX_PROJECTS]:
            if not isinstance(node, dict) or type(node.get("number")) is not int or not node.get("id"):
                continue
            meta = _project_meta(node)
            listed.add(str(meta["number"]))
            self.fetch_project(meta)
        for number in list(state["projects"]):
            if number not in listed:
                state["projects"].pop(number)
                gh_render.remove(_inside(self.cache, f"raw/projects/{int(number)}.json"))
                gh_render.remove(_inside(self.cache, f"raw/projects/{int(number)}.next.json"))

    def fetch_project(self, meta: dict) -> None:
        state, client, number = self.state, self.client, meta["number"]
        note = {"title": meta["title"], "updated": meta["updated"], "cursor": None,
                "file": gh_render.project_file(number, meta["title"])}
        part = _get(self.cache, f"raw/projects/{number}.next.json", None)
        items, cursor = [], None
        if isinstance(part, dict) and part.get("id") == meta["id"] and part.get("updated") == meta["updated"] \
                and part.get("cursor"):
            items, cursor = list(part.get("items") or []), part["cursor"]  # an interrupted read goes on
        while True:
            try:
                data = client.query("PROJECT_ITEMS", {"id": meta["id"], "after": cursor})
            except GhError as exc:
                if exc.kind in ("forbidden", "not_found"):
                    self.res.errors.append({"kind": "project", "text": f"프로젝트 '{meta['title']}' 을 읽을 권한이 없습니다."})
                    return
                raise
            node = data.get("node")
            block = node.get("items") if isinstance(node, dict) else None
            if not isinstance(block, dict):
                self.res.errors.append({"kind": "project", "text": f"프로젝트 '{meta['title']}' 을 읽을 권한이 없습니다."})
                return
            items += [_project_item(n, self.here) for n in block.get("nodes") or [] if isinstance(n, dict)]
            info = block.get("pageInfo") or {}
            more = bool(info.get("hasNextPage")) and bool(info.get("endCursor")) and len(items) < MAX_ITEMS
            cursor = info.get("endCursor") if more else None
            self.say("projects", len(items), None)
            if not more:
                break
            _put(self.cache, f"raw/projects/{number}.next.json",
                 {"id": meta["id"], "updated": meta["updated"], "cursor": cursor, "items": items})
        items = items[:MAX_ITEMS]
        _put(self.cache, f"raw/projects/{number}.json", {"project": meta, "items": items})
        gh_render.remove(_inside(self.cache, f"raw/projects/{number}.next.json"))
        state["projects"][str(number)] = note
        self.save()


def _render(run: _Run) -> None:
    """Documents from the local copies. Whatever is in `out/` and not expected here is removed."""
    cache, state, settings = run.cache, run.state, run.settings
    out = cache / "out"
    expected: set[str] = set()
    items = {int(n): i for n, i in run.items.items() if i.get("kind") in run.kinds}
    meta = _get(cache, "raw/meta.json", {}) or {}
    for number, info in sorted(items.items()):
        rel = info["file"]
        expected.add(rel)
        path = _inside(out, rel)
        if number in run.pending or not path.exists():
            record = _get(cache, f"raw/issues/{number}.json", None)
            if not isinstance(record, dict) or not isinstance(record.get("issue"), dict):
                continue
            comments = record.get("comments") or [] if settings.get("comments") else []
            run.res.changed |= gh_render.write_if_changed(path, gh_render.issue_md(record["issue"], comments))
    if run.kinds:
        run.res.changed |= gh_render.write_if_changed(out / "README-issues.md",
                                                      gh_render.index_md(list(items.values()), meta.get("labels")))
        expected.add("README-issues.md")
        run.res.changed |= gh_render.write_if_changed(out / "milestones.md", gh_render.milestones_md(meta))
        expected.add("milestones.md")
    if settings.get("releases") and meta.get("releases") is not None:
        run.res.changed |= gh_render.write_if_changed(out / "releases.md", gh_render.releases_md(meta))
        expected.add("releases.md")
    known = {n: i["file"] for n, i in items.items()}
    for number, note in sorted(state["projects"].items(), key=lambda p: int(p[0])):
        record = _get(cache, f"raw/projects/{int(number)}.json", None)
        if not isinstance(record, dict) or not isinstance(record.get("project"), dict) \
                or not (settings.get("projects") and run.client.token):
            continue
        rel = gh_render.project_file(int(number), record["project"].get("title"))
        note["file"] = rel
        expected.add(rel)
        run.res.changed |= gh_render.write_if_changed(_inside(out, rel),
                                                      gh_render.project_md(record["project"], record.get("items") or [], known))
    if out.is_dir():
        for path in sorted(out.rglob("*")):
            if path.is_file() and path.relative_to(out).as_posix() not in expected and not path.is_symlink():
                gh_render.remove(path)
                run.res.changed = True
        for folder in sorted((p for p in out.rglob("*") if p.is_dir()), reverse=True):
            try:
                folder.rmdir()
            except OSError:
                pass
    run.pending.clear()
    # raw copies of what is gone
    raw = cache / "raw" / "issues"
    if raw.is_dir():
        for path in raw.glob("*.json"):
            if path.stem.isdigit() and path.stem not in run.items:
                gh_render.remove(path)


def run(client: Client, target: Target, settings: dict, cache: Path, progress=None, write_ok: bool = False,
        full: bool = False) -> Result:
    """Fetch what the settings ask for and render it. Never raises for the network: the outcome is in the Result."""
    job = _Run(client, target, settings, cache, progress, write_ok, full)
    res, state = job.res, client.state
    try:
        cache.mkdir(parents=True, exist_ok=True)
        job.reset_if_needed()
        if job.start():
            job.meta()
            job.issues()
            job.comments()
            job.projects()
            job.deletions()
    except Limited as exc:
        res.complete, res.limited_until = False, (exc.until if exc.reason == "rate" else None)
    except Stopped:
        res.complete, res.stopped = False, True
    except GhError as exc:
        res.complete = False
        res.errors.append({"kind": exc.kind, "text": vault.scrub(exc.message)})
    except OSError as exc:
        res.complete = False
        res.errors.append({"kind": "disk", "text": vault.scrub(f"파일을 쓰지 못했습니다 ({exc.strerror or type(exc).__name__}).")})
    try:
        if job.started:
            _render(job)
    except OSError as exc:
        res.errors.append({"kind": "disk", "text": vault.scrub(f"문서를 쓰지 못했습니다 ({exc.strerror or type(exc).__name__}).")})
    kinds = [i.get("kind") for i in job.items.values()]
    res.counts = {"issues": kinds.count("issue"), "pulls": kinds.count("pull"), "projects": len(state["projects"])}
    state["counts"] = res.counts
    state["limited_until"] = res.limited_until
    state["errors"] = res.errors
    state["last"] = {"at": datetime.now().isoformat(timespec="seconds"), "ok": not res.errors and res.complete,
                     "complete": res.complete, "error": res.error}
    try:
        job.save()
    except OSError:
        pass
    return res
