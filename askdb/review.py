"""What a person still has to confirm, and edits to overrides.yml that touch one line only.

The file is never re-dumped: each decision is a single splice, checked by parsing the result.
"""
from __future__ import annotations

import copy
import hashlib
import os
import tempfile

import yaml

from . import osdep
from .config import Project
from .db import run_query
from .ingest import reason_counts


class ReviewError(Exception):
    def __init__(self, message: str, code: str, snippet: str | None = None):
        super().__init__(message)
        self.code, self.snippet = code, snippet


def read_file(project: Project) -> tuple[str, str, dict, str | None]:
    """(sha, text, parsed data, why it cannot be edited)."""
    if not project.overrides.is_file():
        return "", "", {}, "overrides.yml 파일이 없습니다."
    raw = project.overrides.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")  # no newline translation, so CRLF survives
        data = yaml.safe_load(text)
        yaml.compose(text)
    except (ValueError, yaml.YAMLError) as exc:  # bad bytes, or an impossible date
        return sha, "", {}, f"overrides.yml 형식 오류: {str(exc)[:500]}"
    data = {} if data is None else data
    if not isinstance(data, dict):
        return sha, text, {}, "overrides.yml 의 최상위가 매핑이 아닙니다."
    for key in ("joins", "metrics"):
        if not isinstance(data.get(key), (list, type(None))):
            return sha, text, data, f"overrides.yml 의 {key} 가 목록이 아닙니다."
    return sha, text, data, None


def warehouse_rows(project: Project, sql: str, max_rows: int = 5000) -> list[list]:
    if not project.warehouse.exists():
        return []
    return run_query(project.warehouse, sql, max_rows=max_rows)["rows"]


def warehouse_joins(project: Project) -> list[list]:
    return warehouse_rows(project, "SELECT left_table||'.'||left_column, right_table||'.'||right_column, "
                                   "relationship, match_ratio, status FROM agents.joins ORDER BY 1, 2")


def pair(item) -> frozenset | None:
    """The unordered columns of a well-formed join entry."""
    if isinstance(item, dict):
        ends = (item.get("left"), item.get("right"))
        if all(isinstance(end, str) and "." in end for end in ends):
            return frozenset(ends)
    return None


def text_or_none(value) -> str | None:
    return None if value is None else str(value)


def review_data(project: Project) -> dict:
    sha, _, data, error = read_file(project)
    sections = {k: data[k] if isinstance(data.get(k), list) else [] for k in ("joins", "metrics")}
    entries = {pair(item): item for item in sections["joins"] if pair(item)}
    joins, seen = [], set()
    for left, right, relationship, ratio, status in warehouse_joins(project):
        key = frozenset((left, right))
        seen.add(key)
        item = entries.get(key)
        joins.append({"left": left, "right": right, "relationship": relationship, "match_ratio": ratio,
                      "warehouse_status": status,
                      "file_status": None if item is None else str(item.get("status", "reviewed"))})
    joins += [{"left": item["left"], "right": item["right"],
               "relationship": str(item.get("relationship", "many_to_one")), "match_ratio": None,
               "warehouse_status": None, "file_status": str(item.get("status", "reviewed"))}
              for key, item in entries.items() if key not in seen]

    built = {row[0]: row for row in warehouse_rows(
        project, "SELECT name, description, sql, status, error FROM agents.metrics ORDER BY name")}
    if error is None or data:  # the file parsed
        listed = [(m["name"], m.get("description"), m.get("sql"), str(m.get("status", "draft")))
                  for m in sections["metrics"] if isinstance(m, dict) and isinstance(m.get("name"), str)]
    else:
        listed = [(name, row[1], row[2], None) for name, row in built.items()]
    metrics = [{"name": name, "description": text_or_none(description), "sql": text_or_none(sql),
                "file_status": status,
                "warehouse_status": built[name][3] if name in built else None,
                "error": built[name][4] if name in built else None}
               for name, description, sql, status in listed]

    skipped = {"rows": [], "truncated": False, "by_reason": {}}
    if project.warehouse.exists():
        found = run_query(project.warehouse, "SELECT source, path, reason FROM agents.skipped", max_rows=1000)
        skipped = {"rows": [dict(zip(found["columns"], row)) for row in found["rows"]],
                   "truncated": found["truncated"],
                   # counted over all of them, also when the rows are cut off
                   "by_reason": reason_counts(warehouse_rows(
                       project, "SELECT reason, count(*) FROM agents.skipped GROUP BY 1 ORDER BY 1"))}
    return {
        "warehouse": project.warehouse.exists(),
        "overrides": {"path": str(project.overrides), "sha": sha, "editable": error is None, "error": error},
        "problems": [row[0] for row in warehouse_rows(
            project, "SELECT content FROM agents.root WHERE section='problem' ORDER BY ord", 1000)],
        "joins": joins,
        "metrics": metrics,
        "tables": [{"table": t, "grain": grain, "status": status, "rows": n}
                   for t, grain, status, n in warehouse_rows(
                       project, "SELECT table_name, grain, status, row_count FROM agents.tables "
                                "WHERE status <> 'reviewed' ORDER BY 1", 200)],
        "skipped": skipped,
    }


def line_end(text: str, i: int) -> int:
    end = text.find("\n", i)
    if end < 0:
        return len(text)
    return end - 1 if end > i and text[end - 1] == "\r" else end


def section(root, key: str):
    pairs = root.value if isinstance(root, yaml.MappingNode) else []
    return next(((k, v) for k, v in reversed(pairs) if k.value == key), None)


def tail(text: str, node) -> tuple[int, bool]:
    """The point just after a node's visible content, and whether that is a line start."""
    if isinstance(node, yaml.ScalarNode) and node.style in ("|", ">"):
        return node.end_mark.index, True
    if isinstance(node, yaml.MappingNode) and not node.flow_style and node.value:
        key, value = node.value[-1]
        # An empty value has its marks at the next token, so stop at the key instead.
        empty = value.start_mark.index == value.end_mark.index
        return tail(text, key if empty else value)
    if isinstance(node, yaml.SequenceNode) and not node.flow_style and node.value:
        return tail(text, node.value[-1])
    return line_end(text, node.end_mark.index), False


def insert_line(text: str, node, line: str, nl: str) -> str:
    at, at_line_start = tail(text, node)
    return text[:at] + (line + nl if at_line_start else nl + line) + text[at:]


def set_status(text: str, root, key: str, i: int, status: str) -> str:
    item = section(root, key)[1].value[i]
    if not isinstance(item, yaml.MappingNode):
        raise ValueError("항목이 매핑이 아닙니다")
    for k, v in item.value:
        if k.value == "status":
            return text[:v.start_mark.index] + status + text[v.end_mark.index:]
    if item.flow_style:
        at = item.end_mark.index - 1
        return text[:at] + (", " if item.value else "") + f"status: {status}" + text[at:]
    column = item.value[0][0].start_mark.column
    return insert_line(text, item, " " * column + f"status: {status}", "\r\n" if "\r\n" in text else "\n")


def flow_item(item: dict) -> str:
    return yaml.safe_dump(item, default_flow_style=True, allow_unicode=True, width=10**9,
                          sort_keys=False).strip()


def append_join(text: str, root, item: dict) -> str:
    nl, flow = "\r\n" if "\r\n" in text else "\n", flow_item(item)
    found = section(root, "joins")
    if found is None:
        gap = nl if text and not text.endswith("\n") else ""
        return text + gap + "joins:" + nl + "  - " + flow + nl
    key, value = found
    if not isinstance(value, yaml.SequenceNode) or (value.flow_style and not value.value):
        start = value.start_mark.index  # null or []
        while start and text[start - 1] == " ":
            start -= 1
        text = text[:start] + text[value.end_mark.index:]
        at = line_end(text, key.end_mark.index)
        return text[:at] + nl + "  - " + flow + text[at:]
    if value.flow_style:
        at = value.end_mark.index - 1
        return text[:at] + ", " + flow + text[at:]
    first = value.value[0].start_mark.index
    line = text[text.rfind("\n", 0, first) + 1:first]
    dash = len(line) - len(line.lstrip(" "))
    return insert_line(text, value, " " * dash + "- " + flow, nl)


def current(project: Project, sha: str) -> tuple[str, dict]:
    found, text, data, error = read_file(project)
    if not found:
        raise ReviewError(error, "not_editable")
    if found != sha:
        raise ReviewError("파일이 바뀌었습니다. 새로 고친 뒤 다시 시도하세요.", "stale")
    if error:
        raise ReviewError(error, "not_editable")
    return text, data


def commit(project: Project, splice, expected: dict, snippet: str) -> str:
    """Write the spliced text only if it parses to exactly `expected`."""
    try:
        new = splice()
        ok = yaml.safe_load(new) == expected
    except (yaml.YAMLError, ValueError, AttributeError, IndexError, TypeError):
        ok = False
    if not ok:
        raise ReviewError("자동으로 고칠 수 없는 형식입니다. 아래 내용을 직접 붙여 넣으세요.",
                          "verify_failed", snippet)
    path = project.overrides
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as out:
            out.write(new)
        os.chmod(temp, path.stat().st_mode & 0o7777)
        osdep.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return hashlib.sha256(new.encode("utf-8")).hexdigest()


def set_join(project: Project, left: str, right: str, status: str, sha: str) -> str:
    text, data = current(project, sha)
    items, wanted = data.get("joins") or [], frozenset((left, right))
    found = [i for i, item in enumerate(items) if pair(item) == wanted]
    if len(found) > 1:
        raise ReviewError("같은 조인이 여러 번 있습니다. 직접 편집하세요", "duplicate")
    expected, root = copy.deepcopy(data), yaml.compose(text)
    if found:
        expected["joins"][found[0]]["status"] = status
        return commit(project, lambda: set_status(text, root, "joins", found[0], status),
                      expected, f"status: {status}")
    row = next((r for r in warehouse_joins(project) if frozenset(r[:2]) == wanted), None)
    if row is None:
        raise ReviewError("없는 조인입니다.", "not_found")
    # Orientation and relationship come from the warehouse, never from the caller.
    item = {"left": row[0], "right": row[1], "relationship": row[2], "status": status}
    expected["joins"] = [*items, item]
    return commit(project, lambda: append_join(text, root, item), expected, flow_item(item))


def set_metric(project: Project, name: str, status: str, sha: str) -> str:
    text, data = current(project, sha)
    found = [i for i, item in enumerate(data.get("metrics") or [])
             if isinstance(item, dict) and item.get("name") == name]
    if not found:
        raise ReviewError("overrides.yml 에 없는 지표입니다.", "not_found")
    if len(found) > 1:
        raise ReviewError("같은 이름의 지표가 여러 개입니다. 직접 편집하세요", "duplicate")
    if status == "reviewed" and [name, "broken"] in warehouse_rows(
            project, "SELECT name, status FROM agents.metrics"):
        raise ReviewError("오류가 있는 지표는 승인할 수 없습니다. SQL을 고친 뒤 동기화하세요.", "broken")
    expected, root = copy.deepcopy(data), yaml.compose(text)
    expected["metrics"][found[0]]["status"] = status
    return commit(project, lambda: set_status(text, root, "metrics", found[0], status),
                  expected, f"status: {status}")
