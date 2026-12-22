"""Advisory checks on tables in the selected sections. Never alter text or claim a test passed."""
from __future__ import annotations

import re
from collections import Counter

from . import md


def _label(value):
    return re.sub(r"[\W_]", "", md.plain(value).casefold())


def _short(values):
    first = ", ".join(value[:40] for value in values[:3])
    return first if len(values) <= 3 else first + f" 외 {len(values) - 3}건"


def _table(rows, columns):
    head = [_label(cell) for cell in md._cells(rows[0])]
    wanted = [_label(name) for name in columns]
    missing = [name for name, token in zip(columns, wanted) if head.count(token) != 1]
    if missing:
        return missing, []
    indices = [head.index(token) for token in wanted]
    data = [md._cells(line) for line in rows[2:]]
    return [], [[md.plain(cells[i]).strip() if i < len(cells) else "" for i in indices] for cells in data]


def _ids(rows):
    # Some verification matrices list several requirements in a cell. IDs are project-defined.
    for row in rows:
        for token in re.split(r"[,，、]", row[0]):
            value = token.strip()
            if value and value not in ("-", "—", "미정", "미확인", "미작성", "TBD"):
                yield value


def notices(plan, items, level):
    """Use the same parsed blocks as the exports. A table in a fence or another section cannot satisfy this one."""
    wanted = {_label(title): title for title, part in plan.items() if part.get("columns")}
    if not wanted:
        return []
    current, tables = None, {}
    for block in items:
        if block.level and block.level <= level:
            current = None
            if block.level == level:
                label = _label(block.label)
                current = next((title for token, title in wanted.items() if label.startswith(token)), None)
                if current:
                    tables.setdefault(current, [])
        elif current and block.kind == "rows":
            tables[current].append(block.data)
    warnings, trace = [], {}
    for title, raw in tables.items():
        spec = plan[title]
        if not raw:
            warnings.append(f"{title} 표 누락")
            continue
        candidates = [_table(table, spec["columns"]) for table in raw]
        missing = min((cols for cols, _ in candidates), key=len)
        if missing:
            warnings.append(f"{title} 열 확인({', '.join(missing)})")
            continue
        rows = [row for _, data in candidates for row in data]
        if not rows or any(not all(row) and not (spec.get("group") and row[0] == "미작성") for row in rows):
            warnings.append(f"{title} 빈 칸 확인")
        if spec["role"] in ("requirements", "verification") and spec["columns"][0] == "요구사항 ID":
            trace.setdefault(spec["role"], []).extend(_ids(rows))
    if "requirements" in trace:
        requirements = Counter(trace["requirements"])
        if dupes := [key for key, count in requirements.items() if count > 1]:
            warnings.append("요구사항 ID 중복 " + _short(dupes))
        if "verification" in trace:
            checked = dict.fromkeys(trace["verification"])
            if left := [key for key in requirements if key not in checked]:
                warnings.append("검증 누락 " + _short(left))
            if right := [key for key in checked if key not in requirements]:
                warnings.append("미등록 요구사항 " + _short(right))
    return warnings
