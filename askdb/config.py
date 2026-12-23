"""A project is one directory: sources, human-reviewed semantics, warehouse, outputs."""
from __future__ import annotations

import contextlib
import copy
import datetime
import hashlib
import re
import secrets
import time
from pathlib import Path

import yaml

OVERRIDES_TEMPLATE = """\
# 직접 정의한 분석 기준이 있으면 자동 추정보다 우선합니다. 동기화는 이 파일을 덮어쓰지 않습니다.
# status: reviewed 로 표시한 항목만 에이전트가 '확정 정의'로 취급합니다.

rules: []
#  - "매출에는 취소·환불 주문을 포함하지 않는다."

tables: {}
#  model.sales__orders:
#    description: "주문 원장"
#    grain: "주문 1건"
#    refresh: "매일 sync"
#    status: reviewed

columns: {}
#  model.sales__orders.status:
#    description: "주문 상태"
#    allowed_values: "paid, cancelled, refunded"
#    status: reviewed

joins: []
#  - left: model.sales__orders.customer_id
#    right: model.sales__customers.customer_id
#    relationship: many_to_one
#    status: reviewed        # rejected 로 두면 추정 조인을 제거합니다

metrics: []
#  - name: daily_revenue
#    description: "일 매출"
#    sql: |
#      SELECT order_date, sum(amount) AS revenue
#      FROM model.sales__orders WHERE status = 'paid' GROUP BY 1 ORDER BY 1
#    status: draft
"""


def slug(text: str) -> str:
    """Identifier-safe name that keeps Korean and other unicode letters."""
    out = re.sub(r"\W+", "_", text.strip()).strip("_").lower()
    if not out:
        return "x"
    return f"_{out}" if out[0].isdigit() else out


ANALYTICS_KEYS = ("branches", "history", "emails", "tags", "watch", "max_gb")
ANALYTICS_DEFAULTS = {"branches": "all", "history": "all", "emails": "masked", "tags": False,
                      "watch": 10, "max_gb": 20}
FOLDER_KEYS = ("branches", "emails")


def analytics(entry: dict) -> dict | None:
    """The normalized `analytics:` settings of a source (every key filled with its default), or
    None when the entry has none (then it behaves as before). ValueError, in Korean and naming the
    key, for anything else."""
    if "analytics" not in entry or entry["analytics"] is False:
        return None
    from . import repo_git  # lazily: config stays import-light

    given = entry["analytics"]
    if given is True or given is None:
        given = {}
    if not isinstance(given, dict):
        raise ValueError("analytics 는 설정 묶음이어야 합니다")
    kind = entry.get("type")
    if kind not in ("github", "folder"):
        raise ValueError("analytics 는 GitHub 저장소나 저장소인 폴더에만 쓸 수 있습니다")
    unknown = [str(key) for key in given if key not in ANALYTICS_KEYS]
    if unknown:
        raise ValueError(f"analytics 에 알 수 없는 항목이 있습니다: {', '.join(unknown)}")
    if kind == "folder":
        extra = [key for key in given if key not in FOLDER_KEYS]
        if extra:
            raise ValueError(f"폴더 자료의 analytics 는 branches, emails 만 쓸 수 있습니다: {', '.join(extra)}")
    out = {**ANALYTICS_DEFAULTS, **given}

    branches = out["branches"]
    if isinstance(branches, list):
        if not 1 <= len(branches) <= 50 or not all(isinstance(n, str) and repo_git.valid_branch(n) for n in branches):
            raise ValueError("analytics.branches 의 이름은 1~50개이고 올바른 브랜치 이름이어야 합니다")
    elif branches not in ("all", "default"):
        raise ValueError("analytics.branches 는 all, default 또는 이름 목록입니다")

    history = out["history"]
    if isinstance(history, dict) and len(history) == 1 and "last" in history:
        last = history["last"]
        if type(last) is not int or not 1 <= last <= 500000:
            raise ValueError("analytics.history.last 는 1~500000 사이의 정수입니다")
    elif isinstance(history, dict) and len(history) == 1 and "since" in history:
        since = history["since"]
        if not isinstance(since, str) or not repo_git.DATE.fullmatch(since):
            raise ValueError("analytics.history.since 는 YYYY-MM-DD 형식의 날짜입니다")
        try:
            datetime.date.fromisoformat(since)
        except ValueError:
            raise ValueError("analytics.history.since 는 YYYY-MM-DD 형식의 날짜입니다") from None
    elif history != "all" or isinstance(history, dict):
        raise ValueError("analytics.history 는 all, {last: N}, {since: 날짜} 중 하나입니다")

    if out["emails"] not in ("masked", "domain", "plain"):
        raise ValueError("analytics.emails 는 masked, domain, plain 중 하나입니다")
    if type(out["tags"]) is not bool:
        raise ValueError("analytics.tags 는 true 또는 false 입니다")
    watch = out["watch"]
    if watch is not None and (type(watch) is not int or watch not in (5, 10, 30, 60)):
        raise ValueError("analytics.watch 는 5, 10, 30, 60 또는 null 입니다")
    gb = out["max_gb"]
    if isinstance(gb, bool) or not isinstance(gb, (int, float)) or not 1 <= gb <= 500:
        raise ValueError("analytics.max_gb 는 1~500 사이의 숫자입니다")
    return out


class Project:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.config_path = self.root / "project.yaml"
        self.warehouse = self.root / "warehouse.duckdb"
        self.semantic = self.root / "semantic"
        self.overrides = self.semantic / "overrides.yml"
        self.generated = self.semantic / "generated.yml"
        self.models = self.semantic / "models"
        self.repos = self.root / "repos"
        self.repodata = self.root / "repodata"
        self.sites = self.root / "sites"
        self.artifacts = self.root / "artifacts"
        self.evals = self.root / "evals.yml"
        self.chats = self.root / "chats"
        self.uploads = self.root / "uploads"
        self.local = self.root / "local"
        self.wiki = self.root / "wiki"
        self.categories = self.root / "categories.yml"
        self.backups = self.root.parent / "_backups"  # of the workspace, shared by its projects
        self.pinned: dict | None = None  # `pin`: what a running sync works from
        self.pinned_at: int | None = None

    def init(self) -> None:
        self.models.mkdir(parents=True, exist_ok=True)
        if not self.config_path.exists():
            self.save({"sources": []})
        if not self.overrides.exists():
            self.overrides.write_text(OVERRIDES_TEMPLATE, encoding="utf-8", newline="\n")
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            # specs/: parsed documents and pictures (and what models read of them); relations.json is a person's
            ignore.write_text("warehouse.duckdb*\nrepos/\nsites/\nartifacts/\nchats/\nspecs/*\n!specs/relations.json\n"
                              "vectors/\nmailstore/\nscoped/\npictures/\n",
                              encoding="utf-8", newline="\n")

    def pin(self) -> None:
        """Take the settings as they are now (`project.yaml` and `overrides.yml`) and keep them: from here
        on `load` and `load_overrides` answer with this snapshot, whatever is written to the files meanwhile,
        and `save` is refused. The sync process calls it first, so that an edit made during a sync is kept
        for the next one. `pinned_at` (ns) is the time the warehouse built from this gets."""
        if self.pinned is not None:
            return
        raw = {"config": _bytes(self.config_path), "overrides": _bytes(self.overrides)}
        if raw["config"] is None:
            raise SystemExit(f"프로젝트가 아닙니다: {self.root}  (먼저 `askdb init`)")
        config = yaml.safe_load(raw["config"].decode("utf-8")) or {"sources": []}
        try:
            overrides = self._parse_overrides(raw["overrides"])
        except SystemExit as exc:
            overrides = exc
        self.pinned_at = time.time_ns()
        self.pinned = {"raw": raw, "config": config, "overrides": overrides}

    def unpin(self) -> None:
        """Back to the files (after a sync that ran in this process). `pinned_at` stays: the warehouse has its time."""
        self.pinned = None

    def raw(self, which: str) -> bytes | None:
        """The bytes of `project.yaml` ("config") or `overrides.yml` ("overrides"): the pinned ones after `pin`."""
        if self.pinned is not None:
            return self.pinned["raw"][which]
        return _bytes(self.config_path if which == "config" else self.overrides)

    def digest(self) -> str:
        """sha256 of the settings: `project.yaml` and `overrides.yml` (pinned bytes after `pin`)."""
        out = hashlib.sha256()
        for which in ("config", "overrides"):
            data = self.raw(which)
            out.update(b"-" if data is None else b"+" + hashlib.sha256(data).digest())
        return out.hexdigest()

    def load(self) -> dict:
        if self.pinned is not None and "config" in self.pinned:
            return copy.deepcopy(self.pinned["config"])
        data = _bytes(self.config_path)
        if data is None:
            raise SystemExit(f"프로젝트가 아닙니다: {self.root}  (먼저 `askdb init`)")
        return yaml.safe_load(data.decode("utf-8")) or {"sources": []}

    def save(self, data: dict) -> None:
        """Written to a file of its own and renamed over `project.yaml`: a reader never meets half of it."""
        if self.pinned is not None:
            raise RuntimeError("고정된 설정은 저장하지 않습니다.")
        write_atomic(self.config_path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))

    def load_overrides(self) -> dict:
        """The five sections, each of the right container type, plus what was wrong."""
        if self.pinned is not None:
            if isinstance(self.pinned["overrides"], SystemExit):
                raise SystemExit(*self.pinned["overrides"].args)
            return copy.deepcopy(self.pinned["overrides"])
        return self._parse_overrides(_bytes(self.overrides))

    def _parse_overrides(self, raw: bytes | None) -> dict:
        data = {}
        if raw is not None:
            try:
                data = yaml.safe_load(raw.decode("utf-8")) or {}
            except (yaml.YAMLError, UnicodeDecodeError) as exc:
                raise SystemExit(f"overrides.yml 형식 오류: {exc}") from None
        sections = {"rules": list, "tables": dict, "columns": dict, "joins": list, "metrics": list}
        problems = []
        if not isinstance(data, dict):
            data, problems = {}, ["overrides.yml: 최상위가 매핑이 아님"]
        problems += [f"{key}: 알 수 없는 항목" for key in data if key not in sections]
        out = {}
        for key, kind in sections.items():
            value = data.get(key) or kind()
            if not isinstance(value, kind):
                problems.append(f"{key}: {'매핑' if kind is dict else '목록'}이 아님")
                value = kind()
            out[key] = value
        return {**out, "problems": problems}


def _bytes(path: Path) -> bytes | None:
    """A Windows rename may briefly deny readers access. Only a missing file is absent."""
    pauses = iter((0.005, 0.01, 0.02, 0.04, 0.08, 0.16))
    while True:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except PermissionError:
            from . import osdep

            delay = next(pauses, None)
            if not osdep.WINDOWS or delay is None:
                raise
            time.sleep(delay)


def write_atomic(path: Path, text: str) -> None:
    """`text` into `name.tmp-<hex>` beside `path`, then renamed over it."""
    from . import osdep  # lazily: config stays import-light

    temp = path.with_name(f"{path.name}.tmp-{secrets.token_hex(4)}")
    try:
        temp.write_text(text, encoding="utf-8", newline="\n")
        osdep.replace(temp, path)
    finally:
        if temp.exists():
            with contextlib.suppress(OSError):
                temp.unlink()
