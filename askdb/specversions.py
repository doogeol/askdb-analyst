"""Which edition of a spec, and where documents disagree (docs/design-spec-trust.md §4.4).

`docs.spec_docs` says what each spec file is (family, version, date, role) from its name and its first
page; `docs.conflicts` lists what two readings of the same thing say differently, found at build time with
no model. A question that does not name an edition gets the newest `spec` of the family and the answer
says which; a key that has a conflict shows both values side by side, never a pick. An erratum is not
merged: only a band that says it corrects the table.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

TABLES = {
    "docs.spec_docs": ("source VARCHAR, path VARCHAR, family VARCHAR, version VARCHAR, date VARCHAR, "
                       "role VARCHAR, supersedes VARCHAR"),
    "docs.conflicts": ("source VARCHAR, path VARCHAR, conflict_no INTEGER, kind VARCHAR, key VARCHAR, "
                       "a_value VARCHAR, b_value VARCHAR, b_source VARCHAR, b_path VARCHAR, a_page INTEGER, "
                       "b_page INTEGER, a_quote VARCHAR, b_quote VARCHAR"),
}
KINDS = ("field_def", "table_vs_prose", "proc_order", "quantity", "across_docs", "across_versions")
VERSION = re.compile(r"(?i)(?:(?<![a-z])v|\bversion\s*|\brev(?:ision)?\.?\s*|[ _-])(\d{1,2}\.\d{1,2}[a-z]?)(?![\d.])")
FAMILY = re.compile(r"[A-Za-z][A-Za-z0-9]*")
DATE = re.compile(r"(?i)\b((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{4}|\d{4}-\d{2}(?:-\d{2})?)")
ROLES = [("errata", r"errata|erratum|정오표"), ("appnote", r"app(?:lication)?[ _-]?note|\ban[ _-]\d"),
         ("datasheet", r"data[ _-]?sheet|데이터시트")]
LOOK = 3000  # characters of the first chunk read for a version and a date


def create(con) -> None:
    for name, body in TABLES.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {name} ({body})")


def version_key(version: str | None) -> tuple:
    """1.4b < 1.5; an unknown version is the oldest."""
    m = re.fullmatch(r"(\d+)\.(\d+)([a-z]?)", version or "")
    return (int(m[1]), int(m[2]), m[3]) if m else (-1, 0, "")


def read_name(path: str, head: str = "") -> dict:
    """family, version, date, role of one file from its name and the start of its text."""
    name = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", path.replace("\\", "/").rsplit("/", 1)[-1])
    role = next((r for r, rx in ROLES if re.search(rx, name, re.I)), "spec")
    found = VERSION.search(name) or VERSION.search(" " + head[:LOOK].replace("\n", " "))
    cut = VERSION.search(name)
    stem = name[:cut.start()] if cut else name
    family = (FAMILY.search(stem) or FAMILY.search(name) or [name])[0]
    date = DATE.search(head[:LOOK])
    return {"family": family.lower(), "label": family, "version": found[1].lower() if found else None,
            "date": date[1] if date else None, "role": role}


def build(con, project=None) -> dict:
    """Fill both tables from the sections and chunks already in the warehouse."""
    create(con)
    con.execute("DELETE FROM docs.spec_docs")
    con.execute("DELETE FROM docs.conflicts")
    docs = con.execute("SELECT DISTINCT source, path FROM docs.sections ORDER BY 1, 2").fetchall()
    rows = []
    for source, path in docs:
        head = con.execute("SELECT content FROM docs.chunks WHERE source = ? AND path = ? "
                           "ORDER BY chunk_id LIMIT 1", [source, path]).fetchone()
        info = read_name(path, head[0] if head else "")
        rows.append((source, path, info["family"], info["version"], info["date"], info["role"], None))
    older = {}
    for source, path, family, version, date, role, _ in rows:
        if role == "spec" and version:
            older.setdefault(family, []).append((version_key(version), version))
    final = []
    for source, path, family, version, date, role, _ in rows:
        before = sorted(v for v in older.get(family, []) if version and v[0] < version_key(version))
        final.append((source, path, family, version, date, role, before[-1][1] if before and role == "spec" else None))
    if final:
        con.executemany("INSERT INTO docs.spec_docs VALUES (?, ?, ?, ?, ?, ?, ?)", final)
    n = _conflicts(con)
    return {"docs": len(final), "conflicts": n}


def _same(a, b) -> bool:
    return (a or "").strip().upper() == (b or "").strip().upper()


def _conflicts(con) -> int:
    info = {(s, p): (f, v, r) for s, p, f, v, r in con.execute(
        "SELECT source, path, family, version, role FROM docs.spec_docs").fetchall()}
    fields = con.execute(
        "SELECT f.source, f.path, r.addr_lo, f.bit_hi, f.bit_lo, f.name, f.access, f.reset, f.page, f.quote "
        "FROM docs.fields f JOIN docs.regs r USING (source, path, reg_key) WHERE NOT coalesce(f.reserved, false) "
        "ORDER BY 1, 2, 3, 4 DESC").fetchall()
    out, seen = [], set()

    def add(a, kind, key, av, bv, b, apage, bpage, aq, bq):
        if (a, b, key, av, bv) in seen:
            return
        seen.add((a, b, key, av, bv))
        out.append([a[0], a[1], 0, kind, key, av, bv, b[0], b[1], apage, bpage, aq, bq])

    by_doc = {}
    for row in fields:
        by_doc.setdefault((row[0], row[1]), []).append(row)
    docs = sorted(by_doc)
    for i, a in enumerate(docs):
        for b in docs[i + 1:]:
            fa, fb = info.get(a, ("", None, "spec")), info.get(b, ("", None, "spec"))
            if fa[0] != fb[0] or "errata" in (fa[2], fb[2]):
                continue
            kind = "across_versions" if fa[1] != fb[1] else "across_docs"
            names_b = {(r[2], r[5].upper()): r for r in by_doc[b] if r[5]}
            bits_b = {(r[2], r[3], r[4]): r for r in by_doc[b]}
            for r in by_doc[a]:
                where = f"{r[2]:05X}h"
                same_name = names_b.get((r[2], (r[5] or "").upper()))
                if same_name:
                    diffs = []
                    if (r[3], r[4]) != (same_name[3], same_name[4]):
                        diffs.append((f"{r[5]} 비트", _bits(r), _bits(same_name)))
                    if not _same(r[6], same_name[6]):
                        diffs.append((f"{r[5]} 권한", r[6], same_name[6]))
                    if (r[7] or "") and (same_name[7] or "") and not _same(r[7], same_name[7]):
                        diffs.append((f"{r[5]} reset", r[7], same_name[7]))
                    for what, av, bv in diffs:
                        add(a, kind if kind == "across_versions" else "field_def", f"{where} {what}",
                            str(av), str(bv), b, r[8], same_name[8], r[9], same_name[9])
                else:
                    other = bits_b.get((r[2], r[3], r[4]))
                    if other and other[5] and r[5] and not _same(other[5], r[5]):
                        add(a, "field_def", f"{where}{_bits(r)} 이름", r[5], other[5], b, r[8], other[8], r[9], other[9])
    procs = con.execute(
        "SELECT p.source, p.path, p.name, t.step_no, t.target_text, t.timeout_us, t.timeout_text, t.page, t.text "
        "FROM docs.procs p JOIN docs.proc_steps t USING (source, path, proc_key) ORDER BY 1, 2, 3, 4").fetchall()
    grouped = {}
    for s, p, name, no, target, us, ttext, page, text in procs:
        grouped.setdefault((s, p), {}).setdefault((name or "").lower(), []).append((no, target, us, ttext, page, text))
    for i, a in enumerate(docs := sorted(grouped)):
        for b in docs[i + 1:]:
            fa, fb = info.get(a, ("", None, "spec")), info.get(b, ("", None, "spec"))
            if fa[0] != fb[0] or "errata" in (fa[2], fb[2]):
                continue
            kind = "across_versions" if fa[1] != fb[1] else "across_docs"
            for name, steps in grouped[a].items():
                other = grouped[b].get(name)
                if not other:
                    continue
                ta, tb = [x[1] for x in steps if x[1]], [x[1] for x in other if x[1]]
                if ta != tb and sorted(ta) == sorted(tb):
                    add(a, "proc_order", name, " > ".join(ta), " > ".join(tb), b, steps[0][4], other[0][4],
                        steps[0][5], other[0][5])
                for x, y in zip(steps, other):
                    if x[2] is not None and y[2] is not None and x[2] != y[2]:
                        add(a, "quantity", f"{name} 단계 {x[0]}", x[3] or str(x[2]), y[3] or str(y[2]), b,
                            x[4], y[4], x[5], y[5])
    for source, path, kind, subject, message, page in con.execute(
            "SELECT source, path, kind, subject, message, page FROM docs.rel_issues "
            "WHERE kind IN ('table_vs_prose', 'prose_mismatch')").fetchall():
        out.append([source, path, 0, "table_vs_prose", subject, message, "", source, path, page, page, "", ""])
    counts = {}
    for row in out:
        counts[row[:2].__str__()] = counts.get(row[:2].__str__(), 0) + 1
        row[2] = counts[row[:2].__str__()]
    if out:
        con.executemany("INSERT INTO docs.conflicts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", out)
    return len(out)


def _bits(r) -> str:
    return f"[{r[3]}]" if r[3] == r[4] else f"[{r[3]}:{r[4]}]"


# --- choosing an edition ----------------------------------------------------------------------------

@dataclass
class Selection:
    """The documents a question reads: `paths` are (source, path); `label` heads the answer."""
    paths: list = field(default_factory=list)
    label: str = ""
    explicit: bool = False
    note: str = ""


def pick(con, question: str) -> Selection:
    """The edition named in the question, else the newest spec of each family (no model)."""
    docs = con.execute("SELECT source, path, family, version, date, role FROM docs.spec_docs").fetchall()
    if not docs:
        return Selection()
    asked = {m[1].lower() for m in VERSION.finditer(" " + question)}
    families = {}
    for source, path, family, version, date, role in docs:
        families.setdefault(family, []).append((source, path, version, role))
    named = [f for f in families if re.search(r"(?i)(?<![a-z0-9])" + re.escape(f) + r"(?![a-z0-9])", question)]
    chosen, labels = [], []
    for family, items in sorted(families.items()):
        if named and family not in named:
            continue
        specs = [i for i in items if i[3] == "spec"] or items
        want = [i for i in specs if i[2] in asked]
        top = want or [max(specs, key=lambda i: version_key(i[2]))]
        chosen += [(i[0], i[1]) for i in top]
        pretty = _pretty(con, top[0][0], top[0][1], family)
        labels.append(f"{pretty} {'v' + top[0][2] if top[0][2] else ''} 기준".replace("  ", " "))
    return Selection(chosen, " · ".join(labels), bool(asked), "")


def _pretty(con, source, path, family) -> str:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    m = re.match(r"(?i)" + re.escape(family), name)
    return m[0] if m else family


def versions_of(con) -> dict:
    return {(s, p): (f, v, r) for s, p, f, v, r in con.execute(
        "SELECT source, path, family, version, role FROM docs.spec_docs").fetchall()}


def conflicts_for(con, terms, paths=None) -> list[dict]:
    """Conflicts whose key mentions one of `terms` (a name or an address), in the chosen documents."""
    out = []
    need = [t.lower() for t in terms if t]
    if not need:
        return out
    cols = ("source", "path", "conflict_no", "kind", "key", "a_value", "b_value", "b_source", "b_path",
            "a_page", "b_page", "a_quote", "b_quote")
    ver = versions_of(con)
    for row in con.execute(f"SELECT {', '.join(cols)} FROM docs.conflicts ORDER BY source, path, conflict_no").fetchall():
        item = dict(zip(cols, row))
        hay = f"{item['key']} {item['a_value']} {item['b_value']}".lower()
        if not any(t in hay for t in need):
            continue
        if paths is not None and (item["source"], item["path"]) not in paths and (item["b_source"], item["b_path"]) not in paths:
            continue
        item["a_version"] = (ver.get((item["source"], item["path"])) or ("", None, ""))[1]
        item["b_version"] = (ver.get((item["b_source"], item["b_path"])) or ("", None, ""))[1]
        out.append(item)
    return out


def side_by_side(item: dict) -> str:
    """`v1.4b: RO · v1.5: RW` (older first); documents of one version are told by their file name."""
    a_label = f"v{item['a_version']}" if item.get("a_version") else item["path"].rsplit("/", 1)[-1]
    b_label = f"v{item['b_version']}" if item.get("b_version") else item["b_path"].rsplit("/", 1)[-1]
    pair = [(item["a_version"], a_label, item["a_value"]), (item["b_version"], b_label, item["b_value"])]
    if version_key(pair[0][0]) > version_key(pair[1][0]):
        pair.reverse()
    return " · ".join(f"{label}: {value}" for _, label, value in pair)


def errata_bands(con, terms, paths=None) -> list[dict]:
    """A band for each erratum of the family that mentions a name asked about; the text is never merged."""
    ver = versions_of(con)
    out = []
    for (source, path), (family, version, role) in sorted(ver.items()):
        if role != "errata":
            continue
        for term in terms:
            row = con.execute("SELECT c.start_line, m.page FROM docs.chunks c LEFT JOIN docs.chunk_meta m USING (chunk_id) "
                              "WHERE c.source = ? AND c.path = ? AND contains(upper(c.content), upper(?)) "
                              "ORDER BY c.chunk_id LIMIT 1", [source, path, term]).fetchone()
            if row:
                out.append({"source": source, "path": path, "term": term, "page": row[1], "line": row[0],
                            "text": "정오표가 이 표를 고침 — 쪽 열기"})
                break
    return out
