"""Mind maps: the tree, the fence text, the reading of a model's reply, merging, and the chat grammar
(design mindmap §2, §3, §5, §8.2, §6.4, §9.2).

A map is a tree (JSON, §2). It is stored as a top-level ```mindmap fence inside an ordinary wiki note: an
indented outline a person can read and edit in any editor (§3). `parse` and `dump` are each other's inverse
for every clean tree. `clean` is the one door every tree goes through (a model's JSON, an outline, a request
body): it never raises on shape, only `MapError` when nothing is left.

Pure: no I/O, no clock, no randomness. Imports only `re`, `json`, `hashlib`, `unicodedata`. The page's twin
is `static/mindmapmodel.js`; both read the shared corpus `tests/mindmap_cases.json`.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

MAX_NODES, MAX_DEPTH, MAX_CHILDREN = 500, 6, 60
MAX_LABEL, MAX_SUMMARY, MAX_SOURCES, MAX_SOURCE = 80, 300, 8, 200_000
SHOW_CHILDREN, FOLD_OVER = 12, 60
MAX_TITLE, MAX_REMOVED, READ_DEPTH = 120, 200, 40
DEFAULT_TITLE = "마인드맵"
LAYOUTS = ("auto", "right", "both")

TEXT = {"unreadable": "AI의 답에서 마인드맵을 읽지 못했습니다.", "empty": "읽을 수 있는 항목이 없습니다.",
        "too_large": "마인드맵 글이 너무 깁니다."}
NOTICES = {
    "deduped": "이름이 같은 가지 {n}개를 하나로 합쳤습니다.",
    "too_deep": f"{MAX_DEPTH}단계보다 깊은 가지 {{n}}개를 뺐습니다.",
    "too_wide": f"한 가지 아래 {MAX_CHILDREN}개를 넘는 {{n}}개를 뺐습니다.",
    "too_many": f"마인드맵은 {MAX_NODES}개까지입니다. 얕은 가지부터 남기고 {{n}}개를 뺐습니다.",
    "cut": "AI의 답이 중간에 끊겨, 받은 데까지로 만들었습니다.",
    "bad_refs": "없는 근거 번호 {n}개를 뺐습니다.",
    "outline_reply": "AI가 정한 형식 대신 목록으로 답해, 목록에서 읽었습니다.",
    "fallback": "AI 없이 제목과 링크로 만들었습니다.",
    "model_failed": "AI의 답을 읽지 못해 제목과 링크로 만들었습니다. ({why})",
    "heads_only": "자료가 너무 길어 제목과 첫 문장만 읽었습니다.",
    "joined": "부분 지도 {n}개를 AI 없이 합쳤습니다.",
}

CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
ID = re.compile(r"[a-z0-9]{1,8}")
CID = re.compile(r"c[0-9a-f]{10}")
EID = re.compile(r"[\w.-]{1,64}")
LINES = re.compile(r"\d+(?:-\d+)?")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
LEAD = re.compile(r"^(?:#{1,6}|[-*+•]|\d{1,3}[.)])\s+")
WRAPS = ("**", "__", "`")
LABEL_KEYS = ("label", "name", "title", "topic", "text", "주제", "이름")
CHILD_KEYS = ("children", "branches", "items", "sub", "subtopics", "nodes", "하위", "가지")
SUMMARY_KEYS = ("summary", "desc", "description", "note", "설명", "요약")
SOURCE_KEYS = ("sources", "refs", "source", "ref", "근거", "출처")
WRAPPERS = ("mindmap", "map", "tree", "root")
STEP = "23456789abcdefghijklmnopqrstuvwxyz"
B32 = "abcdefghijklmnopqrstuvwxyz234567"


class MapError(ValueError):
    """A reply or a text that holds no map. `code`: "unreadable" | "empty" | "too_large"."""

    def __init__(self, code: str, text: str | None = None):
        super().__init__(text or TEXT.get(code, code))
        self.code = code


def notice(code: str, **given) -> dict:
    return {"code": code, "text": NOTICES[code].format(**given)}


# --- keys and ids -------------------------------------------------------------------------------------------

def key(label: str) -> str:
    """The name of a branch as it is compared: NFKC, case folded, letters and digits only."""
    text = unicodedata.normalize("NFKC", str(label)).casefold()
    return "".join(c for c in text if unicodedata.category(c)[0] in "LN")


def ident(label: str) -> str:
    """`key`, or the folded label when it has no letter or digit (so that "→" and "…" stay two branches)."""
    return key(label) or str(label).casefold()


def node_id(parent: str, label: str, taken: set[str]) -> str:
    """The id of a branch: base32(sha1(parent id + "/" + key))[:6]. A taken one has its last character
    replaced by 2, 3, … 9, a … z, then its last two by the same counting."""
    digest = hashlib.sha1(f"{parent}/{key(label)}".encode("utf-8")).digest()
    bits = int.from_bytes(digest[:4], "big") >> 2
    base = "".join(B32[(bits >> (25 - 5 * i)) & 31] for i in range(6))
    if base not in taken:
        return base
    for number in range(len(STEP) ** 2):
        tail = STEP[number % len(STEP)] if number < len(STEP) else STEP[(number // len(STEP)) % len(STEP)] + STEP[number % len(STEP)]
        made = base[:6 - len(tail)] + tail
        if made not in taken:
            return made
    return base[:2] + str(len(taken))  # unreachable below 1,000 nodes in one map


# --- reading any tree-like value ------------------------------------------------------------------------------

def tidy(value, mask, most: int) -> str:
    """Text of one line: control characters to spaces, list and heading marks and wrapping emphasis taken off,
    blanks collapsed, masked, cut to `most` characters (the last `…`)."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    text = " ".join(CTRL.sub(" ", str(value)).split())
    for _ in range(4):
        before = text
        text = LEAD.sub("", text)
        for mark in WRAPS:
            if len(text) > 2 * len(mark) and text.startswith(mark) and text.endswith(mark):
                text = text[len(mark):-len(mark)].strip()
        if text == before:
            break
    if mask and text:
        text = " ".join(CTRL.sub(" ", mask(text)).split())
    return text if len(text) <= most else text[:most - 1] + "…"


def valid_path(path, extra: str = "") -> bool:
    return (isinstance(path, str) and 1 <= len(path) <= 500 and ".." not in path and not path.startswith("/")
            and not re.search(r"[\x00-\x1f\x7f-\x9f\\#" + extra + "]", path) and not SCHEME.match(path))


def parse_ref(text: str) -> dict | None:
    """One `@` reference as a source dict (not yet checked by `clean`), or None."""
    text = str(text).strip()
    found = re.fullmatch(r"대화:\s*(c[0-9a-f]{10})(?:#(\S+))?", text)
    if found:
        return {"kind": "chat", "cid": found[1], **({"eid": found[2]} if found[2] else {})}
    found = re.fullmatch(r"자료:\s*([^/]+)/(.+?)(?::(\d+(?:-\d+)?))?", text)
    if found:
        return {"kind": "doc", "source": found[1].strip(), "path": found[2].strip(), **({"lines": found[3]} if found[3] else {})}
    path, _, heading = text.partition("#")
    path = path.strip()
    if path.endswith(".md"):
        return {"kind": "page", "path": path, **({"heading": heading.strip()} if heading.strip() else {})}
    return None


def clean_source(item) -> dict | None:
    if isinstance(item, str):
        item = parse_ref(item)
    if not isinstance(item, dict):
        return None
    kind = item.get("kind")
    if kind == "page":
        if not valid_path(item.get("path")) or not item["path"].endswith(".md"):
            return None
        heading = " ".join(CTRL.sub(" ", item["heading"]).split())[:200] if isinstance(item.get("heading"), str) else ""
        return {"kind": "page", "path": item["path"], **({"heading": heading} if heading else {})}
    if kind == "chat":
        if not (isinstance(item.get("cid"), str) and CID.fullmatch(item["cid"])):
            return None
        eid = item.get("eid")
        return {"kind": "chat", "cid": item["cid"], **({"eid": eid} if isinstance(eid, str) and EID.fullmatch(eid) else {})}
    if kind == "doc":
        source, path, lines = item.get("source"), item.get("path"), item.get("lines")
        if not (isinstance(source, str) and 1 <= len(source) <= 200 and not re.search(r"[\x00-\x1f\x7f-\x9f/\\:]", source)
                and valid_path(path, ":")):
            return None
        return {"kind": "doc", "source": source, "path": path,
                **({"lines": lines} if isinstance(lines, str) and LINES.fullmatch(lines) else {})}
    return None


def clean_from(given) -> dict | None:
    if not isinstance(given, dict):
        return None
    kind = given.get("type")
    if kind == "notes":
        paths = given.get("paths")
        if not isinstance(paths, list):
            return None
        good = list(dict.fromkeys(p for p in paths if valid_path(p, "|")))[:200]
        return {"type": "notes", "paths": good} if good else None
    if kind == "folder":
        return {"type": "folder", "path": given["path"]} if valid_path(given.get("path"), "|") else None
    if kind == "wiki":
        return {"type": "wiki"}
    if kind == "chat":
        return {"type": "chat", "cid": given["cid"]} if isinstance(given.get("cid"), str) and CID.fullmatch(given["cid"]) else None
    if kind == "answer":
        cid, eid = given.get("cid"), given.get("eid")
        if isinstance(cid, str) and CID.fullmatch(cid) and isinstance(eid, str) and EID.fullmatch(eid):
            return {"type": "answer", "cid": cid, "eid": eid}
    return None


class Reading:
    """What one `clean` call counts while it reads."""

    def __init__(self, mask, units):
        self.mask, self.units = mask, units
        self.deduped = self.too_deep = self.too_wide = self.too_many = self.bad = 0


def source_list(value, st: Reading) -> list[dict]:
    items = value if isinstance(value, list) else [] if value is None else [value]
    out = []
    for item in items:
        number = None
        if isinstance(item, int) and not isinstance(item, bool):
            number = item
        elif isinstance(item, str) and (found := re.fullmatch(r"\[?[Ss]?(\d+)\]?", item.strip())):
            number = int(found[1])
        if number is not None:
            if st.units and 1 <= number <= len(st.units) and isinstance(st.units[number - 1].get("ref"), dict):
                item = dict(st.units[number - 1]["ref"])
            else:
                st.bad += 1
                continue
        source = clean_source(item)
        if source and source not in out:
            out.append(source)
    return out[:MAX_SOURCES]


def make(label: str, summary: str = "", sources=None, children=None, **marks) -> dict:
    return {"label": label, "summary": summary, "sources": sources or [], "edited": bool(marks.get("edited")),
            "added": bool(marks.get("added")), "folded": bool(marks.get("folded")), "id": marks.get("id"),
            "children": children or []}


def read(value, depth: int, st: Reading) -> list[dict]:
    """The nodes a value stands for: one for a string or a dict with a label; the siblings of a list; a
    node without a label is dropped and its children take its place."""
    if depth > READ_DEPTH or value is None or isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        value = str(value)
    if isinstance(value, str):
        label = tidy(value, st.mask, MAX_LABEL)
        return [make(label)] if label else []
    if isinstance(value, list):
        return [n for item in value for n in read(item, depth, st)]
    if not isinstance(value, dict):
        return []
    label_key = next((k for k in LABEL_KEYS if k in value), None)
    if label_key is None:
        keyed = [(k, v) for k, v in value.items() if isinstance(v, list)]
        if keyed and len(keyed) == len(value):   # {"label": [children]} (several: siblings)
            out = []
            for name, kids in keyed:
                label = tidy(name, st.mask, MAX_LABEL)
                children = [n for kid in kids for n in read(kid, depth + 1, st)]
                out += [make(label, children=children)] if label else children
            return out
        return []
    label = tidy(value[label_key], st.mask, MAX_LABEL)
    kids = next((value[k] for k in CHILD_KEYS if isinstance(value.get(k), (list, dict))), [])
    children = [n for n in read(kids, depth + 1, st)] if depth + 1 <= READ_DEPTH else []
    if not label:
        return children
    summary = next((tidy(value[k], st.mask, MAX_SUMMARY) for k in SUMMARY_KEYS if k in value), "")
    if summary and key(summary) == key(label):
        summary = ""
    sources = source_list(next((value[k] for k in SOURCE_KEYS if k in value), None), st)
    given = value.get("id")
    return [make(label, summary, sources, children, edited=value.get("edited") is True,
                 added=value.get("added") is True, folded=value.get("folded") is True,
                 id=given if isinstance(given, str) and ID.fullmatch(given) else None)]


def union(a: list, b: list) -> list:
    return (a + [s for s in b if s not in a])[:MAX_SOURCES]


def merge_same(children: list[dict], st: Reading) -> list[dict]:
    out, seen = [], {}
    for child in children:
        first = seen.get(ident(child["label"]))
        if first is None:
            seen[ident(child["label"])] = child
            out.append(child)
            continue
        first["children"] += child["children"]
        first["sources"] = union(first["sources"], child["sources"])
        first["summary"] = first["summary"] or child["summary"]
        first["edited"], first["added"] = first["edited"] or child["edited"], first["added"] or child["added"]
        st.deduped += 1
    return out


def size(node: dict) -> int:
    total, stack = 0, [node]
    while stack:
        item = stack.pop()
        total += 1
        stack.extend(item["children"])
    return total


def shape(node: dict, depth: int, st: Reading) -> None:
    """Steps 6 to 9 of §5.2 below `node`: same-name siblings, a lone same-name child, depth, width."""
    node["children"] = merge_same(node["children"], st)
    while len(node["children"]) == 1 and ident(node["children"][0]["label"]) == ident(node["label"]):
        node["children"] = merge_same(node["children"][0]["children"], st)
    if depth >= MAX_DEPTH:
        st.too_deep += sum(size(c) for c in node["children"])
        node["children"] = []
    if len(node["children"]) > MAX_CHILDREN:
        st.too_wide += len(node["children"]) - MAX_CHILDREN
        node["children"] = node["children"][:MAX_CHILDREN]
    for child in node["children"]:
        shape(child, depth + 1, st)


def limit_total(root: dict, st: Reading) -> None:
    """Breadth first, the first `MAX_NODES` stay."""
    total = size(root)
    if total <= MAX_NODES:
        return
    keep, queue = set(), [root]
    while queue and len(keep) < MAX_NODES:
        row, queue = queue, []
        for node in row:
            if len(keep) >= MAX_NODES:
                break
            keep.add(id(node))
            queue.extend(node["children"])
    stack = [root]
    while stack:
        node = stack.pop()
        node["children"] = [c for c in node["children"] if id(c) in keep]
        stack.extend(node["children"])
    st.too_many += total - len(keep)


def finish(root: dict) -> dict:
    """The node as a tree node: ids are given in pre-order (a valid given one that no earlier node has stays)."""
    owners, order, stack = set(), [], [(root, None)]
    while stack:
        node, parent = stack.pop()
        order.append((node, parent))
        stack.extend((c, node) for c in reversed(node["children"]))
    reserved = set()
    for node, _ in order:
        if node is not root and node["id"] and node["id"] != "r" and node["id"] not in reserved:
            reserved.add(node["id"])
    taken, used = {"r"}, set()
    root["id"] = "r"
    for node, parent in order:
        if node is root:
            continue
        given = node["id"]
        if given and given not in used and given != "r":
            node["id"] = given
        else:
            node["id"] = node_id(parent["id"], node["label"], taken | reserved)
        used.add(node["id"])
        taken.add(node["id"])
    out = {}
    for node, parent in order:
        out[id(node)] = {"id": node["id"], "label": node["label"], "summary": node["summary"], "sources": node["sources"],
                         "edited": node["edited"], "added": node["added"], "folded": node["folded"], "children": []}
        if parent is not None:
            out[id(parent)]["children"].append(out[id(node)])
    return out[id(root)]


def clean(given, mask=None, units: list[dict] | None = None) -> tuple[dict, list[dict]]:
    """Any tree-like value as a tree (§2) and the notices of what had to be mended (§5.2). MapError("empty")
    when nothing is left. `mask(text)` hides secrets in every text; `units` resolves reference numbers."""
    st = Reading(mask, units)
    meta, value = {}, given
    for _ in range(4):
        if isinstance(value, dict):
            for name in ("title", "from", "layout", "removed"):
                if name in value and name not in meta:
                    meta[name] = value[name]
            found = [k for k in WRAPPERS if k in value]
            if len(found) == 1 and isinstance(value[found[0]], (dict, list)):
                value = value[found[0]]
                continue
        break
    title = tidy(meta.get("title"), mask, MAX_TITLE)
    if isinstance(value, list):
        value = {"label": title or DEFAULT_TITLE, "children": value}
    nodes = read(value, 0, st)
    if not nodes:
        raise MapError("empty")
    root = nodes[0] if len(nodes) == 1 else make(title or DEFAULT_TITLE, children=nodes)
    shape(root, 0, st)
    limit_total(root, st)
    tree_root = finish(root)
    removed = meta.get("removed")
    removed = list(dict.fromkeys(r for r in removed if isinstance(r, str) and ID.fullmatch(r)))[-MAX_REMOVED:] \
        if isinstance(removed, list) else []
    layout = meta.get("layout")
    tree = {"version": 1, "title": title or tree_root["label"], "from": clean_from(meta.get("from")),
            "layout": layout if layout in LAYOUTS else "auto", "removed": removed, "root": tree_root}
    notes = [notice(code, n=n) for code, n in (("deduped", st.deduped), ("too_deep", st.too_deep),
                                               ("too_wide", st.too_wide), ("too_many", st.too_many),
                                               ("bad_refs", st.bad)) if n]
    return tree, notes


# --- walking ---------------------------------------------------------------------------------------------------

def walk(tree: dict):
    """(node, parent, depth) in pre-order."""
    stack = [(tree["root"], None, 0)]
    while stack:
        node, parent, depth = stack.pop()
        yield node, parent, depth
        stack.extend((c, node, depth + 1) for c in reversed(node["children"]))


def count(tree: dict) -> int:
    return sum(1 for _ in walk(tree))


def find(tree: dict, node: str) -> dict | None:
    return next((n for n, _, _ in walk(tree) if n["id"] == node), None)


def path_of(tree: dict, node: str) -> list[dict]:
    """The nodes from the root down to `node` (LookupError when there is none)."""
    stack = [(tree["root"], [tree["root"]])]
    while stack:
        item, way = stack.pop()
        if item["id"] == node:
            return way
        stack.extend((c, way + [c]) for c in reversed(item["children"]))
    raise LookupError(node)


def clone(value):
    return json.loads(json.dumps(value))


# --- tolerant JSON ------------------------------------------------------------------------------------------------

THOUGHT = re.compile(r"<think>.*?</think>|<think>.*\Z", re.S | re.I)
FENCED = re.compile(r"(?m)^[ \t]*(?:`{3,}|~{3,})[^\n]*\n(.*?)(?:^[ \t]*(?:`{3,}|~{3,})[ \t]*$|\Z)", re.S)
WORD = re.compile(r"[A-Za-z_가-힣][\w가-힣 ]*")
OUTLINE_LINE = re.compile(r"(?m)^[ \t]*(?:[-*+•]|\d+[.)]|#{1,6})[ \t]+\S")
DOUBLE, SINGLE = '"“”„', "'‘’"


def unthought(text: str) -> str:
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    return THOUGHT.sub("", text)


def balanced(text: str) -> str | None:
    """The prefix of `text` (which starts at an opener) up to where the brackets are all closed."""
    depth, in_str, esc = 0, False, False
    for at, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return text[:at + 1]
    return None


def normalise(text: str) -> str:
    """JSON out of what models write: smart and single quotes, comments, trailing commas, Python literals,
    unquoted keys, a lone `...`."""
    out, at, size_ = [], 0, len(text)
    while at < size_:
        ch = text[at]
        if ch in DOUBLE or ch in SINGLE:
            single = ch in SINGLE
            closers = ("'" if ch == "'" else SINGLE) if single else ('"' if ch == '"' else DOUBLE)
            body, at = [], at + 1
            closed = False
            while at < size_:
                c = text[at]
                if c == "\\" and at + 1 < size_:
                    nxt = text[at + 1]
                    body.append("'" if single and nxt == "'" else c + nxt)
                    at += 2
                    continue
                if c in closers:
                    closed = True
                    at += 1
                    break
                body.append('\\"' if single and c == '"' else c)
                at += 1
            out.append('"' + "".join(body) + ('"' if closed else ""))
            continue
        if text.startswith("//", at):
            at = text.find("\n", at)
            at = size_ if at < 0 else at
            continue
        if text.startswith("/*", at):
            end = text.find("*/", at + 2)
            at = size_ if end < 0 else end + 2
            continue
        if text.startswith("...", at) or ch == "…":
            at += 3 if ch == "." else 1
            while at < size_ and text[at] in " \t\r\n":
                at += 1
            if at < size_ and text[at] == ",":
                at += 1
            continue
        if ch in "}]":
            end = len(out) - 1
            while end >= 0 and out[end].isspace():
                end -= 1
            if end >= 0 and out[end] == ",":
                del out[end]
        elif WORD.match(ch):
            word = WORD.match(text, at)[0]
            bare = word.rstrip()
            after = at + len(bare)
            probe = after
            while probe < size_ and text[probe] in " \t\r\n":
                probe += 1
            if probe < size_ and text[probe] == ":":
                out.append(json.dumps(bare, ensure_ascii=False))
            else:
                out.append({"True": "true", "False": "false", "None": "null"}.get(bare, bare))
            at = after
            continue
        out.append(ch)
        at += 1
    return "".join(out)


def scan(text: str) -> tuple[list[str], bool, bool, list[int]]:
    """(open brackets, inside a string, after a backslash, positions of the commas outside strings)."""
    stack, commas, in_str, esc = [], [], False, False
    for at, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
        elif ch == ",":
            commas.append(at)
    return stack, in_str, esc, commas


def last_string(text: str) -> int | None:
    """Where the string that ends `text` starts."""
    start, in_str, esc, ended = 0, False, False, None
    for at, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str, ended = False, (start, at + 1)
        elif ch == '"':
            in_str, start = True, at
    return ended[0] if ended and ended[1] == len(text) else None


def trim_tail(text: str) -> str:
    """A cut text without the half of a token it ends in: a dangling `"key":`, `"key"`, `:` or `,`, an
    unfinished number or literal."""
    for _ in range(40):
        text = text.rstrip()
        if text.endswith(","):
            text = text[:-1]
        elif text.endswith(":"):
            text = text[:-1].rstrip()
            start = last_string(text)
            text = text[:start] if start is not None else text
        elif text.endswith('"'):
            start = last_string(text)
            before = text[:start].rstrip() if start is not None else ""
            stack = scan(before)[0]
            if start is not None and stack and stack[-1] == "{" and before[-1:] in ("{", ","):
                text = before   # a key with no value
            else:
                break
        elif (found := re.search(r"[\w.+\-]+$", text)):
            try:
                json.loads(found[0])
                break
            except ValueError:
                text = text[:found.start()]
        else:
            break
    return text


def close_cut(text: str):
    """The value a cut text makes when it is closed, or None: closed strings, no half tokens, closed brackets;
    when that does not read, the text goes back to an earlier comma."""
    for _ in range(30):
        stack, in_str, esc, commas = scan(text)
        shut = (text[:-1] if esc else text) + ('"' if in_str else "")
        shut = trim_tail(shut)
        stack = scan(shut)[0]
        try:
            return json.loads(shut + "".join("}" if b == "{" else "]" for b in reversed(stack)), strict=False)
        except (ValueError, RecursionError):
            if not commas:
                return None
            text = text[:commas[-1]]
    return None


def useful(value) -> bool:
    return isinstance(value, dict) or (isinstance(value, list) and any(isinstance(x, (dict, str)) for x in value))


def attempt(text: str):
    """(value, was_cut) of a text that starts at an opener."""
    norm = normalise(text)
    for candidate in (balanced(text), balanced(norm) or norm):
        try:
            value = json.loads(candidate or "", strict=False)
            if useful(value):
                return value, False
        except (ValueError, RecursionError):
            pass
    value = close_cut(norm)
    return (value, True) if useful(value) else (None, False)


def loads_loose(text: str) -> tuple[object | None, bool]:
    """(the dict or list a model's reply holds, whether it was cut). Never raises."""
    text = unthought(str(text or ""))
    region = next((m[1] for m in FENCED.finditer(text) if "{" in m[1] or "[" in m[1]), None)
    if region is None:
        starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
        if not starts:
            return None, False
        region = text[min(starts):]
    openers = [i for i, ch in enumerate(region) if ch in "{["][:8]
    for start in openers:
        value, cut = attempt(region[start:])
        if value is not None:
            return value, cut
    return None, False


def read_reply(reply: str, units: list[dict] | None = None, mask=None) -> tuple[dict, list[dict]]:
    """The tree a model's reply holds, and the notices. MapError "unreadable" (no JSON, no outline) or "empty"
    (fewer than two nodes)."""
    text = unthought(str(reply or ""))
    value, cut = loads_loose(text)
    extra = []
    if value is not None:
        tree, notes = clean(value, mask, units)
        extra = [notice("cut")] if cut else []
    else:
        if len(OUTLINE_LINE.findall(text)) < 2:
            raise MapError("unreadable")
        body = next((m[1] for m in FENCED.finditer(text)), text)
        found = parse_with(body, mask)
        if found is None:
            raise MapError("unreadable")
        tree, notes = found
        extra = [notice("outline_reply")]
    if count(tree) < 2:
        raise MapError("empty")
    order = {code: at for at, code in enumerate(NOTICES)}
    return tree, sorted(notes + extra, key=lambda n: order[n["code"]])


# --- the fence text -------------------------------------------------------------------------------------------------

NODE = re.compile(r"^( *)(?:[-*+•]|\d{1,3}[.)]) +(.*?)(?: \^([a-z0-9]{1,8})([!+~]{0,3}))?\s*$")
HEAD = re.compile(r"^( *)(#{1,6})[ \t]+(.*?)(?: \^([a-z0-9]{1,8})([!+~]{0,3}))?\s*$")
HEADER = re.compile(r"^(제목|title|만든\s*곳|from|배치|layout|뺀\s*것|removed)\s*[:：]\s*(.*?)\s*$", re.I)
HEADER_NAMES = {"제목": "title", "title": "title", "만든곳": "from", "from": "from", "배치": "layout", "layout": "layout",
                "뺀것": "removed", "removed": "removed"}
LAYOUT_WORDS = {"자동": "auto", "오른쪽": "right", "양쪽": "both", "auto": "auto", "right": "right", "both": "both"}
WORDS_OF = {"auto": "자동", "right": "오른쪽", "both": "양쪽"}


def origin_of(text: str) -> dict | None:
    """The `만든 곳` header as a `from` (checked later by `clean`)."""
    text = text.strip()
    if text == "위키":
        return {"type": "wiki"}
    kind, _, rest = text.partition(" ")
    rest = rest.strip()
    if kind == "노트":
        return {"type": "notes", "paths": [p.strip() for p in rest.split(" | ") if p.strip()]}
    if kind == "폴더":
        return {"type": "folder", "path": rest}
    if kind == "대화":
        return {"type": "chat", "cid": rest}
    if kind == "답":
        cid, _, eid = rest.partition(" ")
        return {"type": "answer", "cid": cid, "eid": eid.strip()}
    return None


def parse_with(source: str, mask=None) -> tuple[dict, list[dict]] | None:
    text = str(source or "")[:MAX_SOURCE]
    header, roots, stack, last = {}, [], [], None
    for raw in text.split("\n"):
        line = raw.replace("\r", "").rstrip()
        lead = len(line) - len(line.lstrip(" \t"))
        line = line[:lead].replace("\t", "  ") + line[lead:]
        shown = line.lstrip()
        if not shown or shown.startswith("%%"):
            continue
        if last is None and (found := HEADER.match(shown)):
            header[HEADER_NAMES[re.sub(r"\s+", "", found[1]).lower()]] = found[2]
            continue
        if shown[0] == ">":
            if last is not None:
                last["note"].append(shown[1:].lstrip(" ") if shown[1:2] == " " else shown[1:].strip())
            continue
        if shown[0] == "@":
            ref = parse_ref(shown[1:]) if last is not None else None
            if ref:
                last["sources"].append(ref)
            continue
        if found := HEAD.match(line):
            indent, label, given, marks = 2 * (len(found[2]) - 1), found[3], found[4], found[5] or ""
        elif found := NODE.match(line):
            indent, label, given, marks = len(found[1]), found[2], found[3], found[4] or ""
        else:
            continue
        last = {"label": label, "id": given, "edited": "!" in marks, "added": "+" in marks, "folded": "~" in marks,
                "sources": [], "note": [], "children": []}
        while stack and stack[-1][0] >= indent:
            stack.pop()
        (stack[-1][1]["children"] if stack else roots).append(last)
        stack.append((indent, last))
    if not roots:
        return None

    def plain(node: dict) -> dict:
        return {"label": node["label"], "id": node["id"], "edited": node["edited"], "added": node["added"],
                "folded": node["folded"], "sources": node["sources"], "summary": " ".join(node["note"]),
                "children": [plain(c) for c in node["children"]]}

    title = header.get("title", "")
    nodes = [plain(n) for n in roots]
    root = nodes[0] if len(nodes) == 1 else {"label": title or DEFAULT_TITLE, "children": nodes}
    removed = [i for i in header.get("removed", "").split() if ID.fullmatch(i)]
    layout = LAYOUT_WORDS.get(header.get("layout", "").strip().lower(), "auto")
    try:
        return clean({"title": title, "from": origin_of(header["from"]) if "from" in header else None, "layout": layout,
                      "removed": removed, "root": root}, mask)
    except MapError:
        return None


def parse(source: str) -> tuple[dict, list[dict]] | None:
    """The tree a fence's text holds (§3.2), tolerant of what hands write; None without a node. Never raises."""
    return parse_with(source)


def one_line(text) -> str:
    return " ".join(CTRL.sub(" ", str(text)).split())


def ref_text(source: dict) -> str:
    if source["kind"] == "chat":
        return f"대화:{source['cid']}" + (f"#{source['eid']}" if source.get("eid") else "")
    if source["kind"] == "doc":
        return f"자료:{source['source']}/{source['path']}" + (f":{source['lines']}" if source.get("lines") else "")
    return source["path"] + (f"#{source['heading']}" if source.get("heading") else "")


def origin_text(origin: dict) -> str:
    kind = origin["type"]
    return {"notes": lambda: "노트 " + " | ".join(origin["paths"]), "folder": lambda: "폴더 " + origin["path"],
            "wiki": lambda: "위키", "chat": lambda: "대화 " + origin["cid"],
            "answer": lambda: f"답 {origin['cid']} {origin['eid']}"}[kind]()


def dump(tree: dict) -> str:
    """The canonical fence text of a clean tree (§3.3): `parse(dump(t)) == t`. Ends in one newline."""
    lines = [f"제목: {one_line(tree['title'])}"]
    if tree.get("from"):
        lines.append(f"만든 곳: {origin_text(tree['from'])}")
    if tree.get("layout", "auto") != "auto":
        lines.append(f"배치: {WORDS_OF[tree['layout']]}")
    if tree.get("removed"):
        lines.append("뺀 것: " + " ".join(tree["removed"]))
    for node, _, depth in walk(tree):
        pad = "  " * depth
        marks = ("!" if node["edited"] else "") + ("+" if node["added"] else "") + ("~" if node["folded"] else "")
        lines.append(f"{pad}- {one_line(node['label'])} ^{node['id']}{marks}")
        if node["summary"]:
            lines.append(f"{pad}  > {one_line(node['summary'])}")
        lines.extend(f"{pad}  @ {ref_text(s)}" for s in node["sources"])
    return "\n".join(lines) + "\n"


# --- fences in a note -----------------------------------------------------------------------------------------------

OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*([^\s`]*)([^\n]*)$")
LINE = re.compile(r"[^\n]*\n|[^\n]+")
MAP_FENCE = re.compile(rb"(?m)^(`{3,}|~{3,})mindmap[ \t]*\r?$")


def scan_fences(text: str) -> list[dict]:
    """Every top-level fence: {"lang", "start" (of the opening line), "begin" (of the text), "end" (of the text),
    "stop" (end of the closing line)}. A fence inside another is no fence; one inside a list or a quote is not
    top level (its line does not start with the mark)."""
    out, fence = [], None
    for found in LINE.finditer(text):
        line = found[0].rstrip("\n").rstrip("\r")
        if fence is None:
            opening = OPEN.match(line)
            if opening and not (opening[1][0] == "`" and "`" in opening[3]):
                fence = {"mark": opening[1], "lang": opening[2].lower(), "start": found.start(), "begin": found.end()}
            continue
        stripped = line.strip(" ")
        if len(line) - len(line.lstrip(" ")) <= 3 and len(stripped) >= len(fence["mark"]) \
                and stripped == fence["mark"][0] * len(stripped):
            out.append({"lang": fence["lang"], "start": fence["start"], "begin": fence["begin"], "end": found.start(),
                        "stop": found.start() + len(line)})
            fence = None
    if fence:
        out.append({"lang": fence["lang"], "start": fence["start"], "begin": fence["begin"], "end": len(text),
                    "stop": len(text)})
    return out


def fences(body: str) -> list[tuple[int, int, str]]:
    """(start, end, source) of the top-level mindmap fences: offsets of the text between the fence lines."""
    return [(f["begin"], f["end"], body[f["begin"]:f["end"]]) for f in scan_fences(body) if f["lang"] == "mindmap"]


def replace_fence(body: str, n: int, source: str) -> str:
    """`body` with the text of its n-th mindmap fence replaced; every other byte stays. LookupError."""
    found = fences(body)
    if not 0 <= n < len(found):
        raise LookupError(n)
    start, end, _ = found[n]
    if source and not source.endswith("\n"):
        source += "\n"
    return body[:start] + source + body[end:]


def has_map(raw: bytes) -> bool:
    return bool(MAP_FENCE.search(raw))


def unindexed(text: str) -> str:
    """The text with each mindmap fence as the one line `마인드맵: <title>`, so that a map's labels are not
    indexed or searched as evidence (§10)."""
    if "mindmap" not in text:
        return text
    pieces, last = [], 0
    for fence in scan_fences(text):
        if fence["lang"] != "mindmap":
            continue
        found = parse(text[fence["begin"]:fence["end"]])
        pieces += [text[last:fence["start"]], f"마인드맵: {found[0]['title'] if found else DEFAULT_TITLE}"]
        last = fence["stop"]
    return "".join(pieces) + text[last:]


# --- merging (§8.2) and growing a branch -----------------------------------------------------------------------------

def merge(old: dict, new: dict) -> tuple[dict, dict]:
    """The saved map `old` (with a person's edits) and the regenerated `new` as one: (tree, counts)."""
    out = clone(old)
    by_id = {n["id"]: n for n, _, _ in walk(out)}
    matched, used = {}, set()
    pairs = list(walk(new))
    for node, parent, _ in pairs:
        found = by_id.get(node["id"])
        if found is not None and found["id"] in used:
            found = None
        if found is None:
            wanted = ident(node["label"])
            if parent is not None and parent["id"] in matched:
                found = next((c for c in matched[parent["id"]]["children"]
                              if c["id"] not in used and ident(c["label"]) == wanted), None)
            if found is None:
                same = [n for n, _, _ in walk(out) if n["id"] not in used and ident(n["label"]) == wanted]
                found = same[0] if len(same) == 1 else None
        if found is not None:
            matched[node["id"]] = found
            used.add(found["id"])
    counts = {"kept": 0, "updated": 0, "added": 0, "removed": 0}
    for node, _, _ in pairs:
        o = matched.get(node["id"])
        if o is None:
            continue
        if o["edited"]:
            o["sources"] = union(o["sources"], node["sources"])
            counts["kept"] += 1
        else:
            if (o["label"], o["summary"], o["sources"]) != (node["label"], node["summary"], node["sources"]):
                counts["updated"] += 1
            o["label"], o["summary"], o["sources"], o["added"] = node["label"], node["summary"], clone(node["sources"]), False
    taken = {n["id"] for n, _, _ in walk(out)}
    tombs = set(old.get("removed") or [])
    placed, skipped, fixed = dict(matched), set(), {id(o) for o in matched.values()}
    for node, parent, _ in pairs:
        if node["id"] in placed or parent is None:
            continue
        if parent["id"] in skipped or parent["id"] not in placed:
            skipped.add(node["id"])
            continue
        home = placed[parent["id"]]
        if node["id"] in tombs or node_id(home["id"], node["label"], set()) in tombs:
            skipped.add(node["id"])
            continue
        fresh = node_id(home["id"], node["label"], taken)
        taken.add(fresh)
        item = {**clone({k: v for k, v in node.items() if k != "children"}), "id": fresh, "children": []}
        home["children"].append(item)
        placed[node["id"]] = item
        fixed.add(id(item))
        counts["added"] += 1

    def stays(node: dict) -> bool:
        node["children"] = [c for c in node["children"] if stays(c)]
        if id(node) in fixed or node is out["root"]:
            return True
        if node["edited"]:
            counts["kept"] += 1
            return True
        if node["children"]:
            return True
        counts["removed"] += 1
        return False

    stays(out["root"])
    out["from"] = old.get("from") or new.get("from")
    return clean(out)[0], counts


def graft(tree: dict, node: str, children: list[dict]) -> tuple[dict, int]:
    """`children` (clean nodes) added under `node`, each marked as added by the AI; a name the node already has
    or that a person removed is skipped. LookupError when there is no such node."""
    out = clone(tree)
    target = find(out, node)
    if target is None:
        raise LookupError(node)
    have = {ident(c["label"]) for c in target["children"]}
    gone = set(out.get("removed") or [])

    def fresh(item: dict) -> dict:
        return {**item, "id": None, "added": True, "edited": False, "children": [fresh(c) for c in item["children"]]}

    for child in clone(children):
        if ident(child["label"]) in have or child.get("id") in gone or node_id(target["id"], child["label"], set()) in gone:
            continue
        have.add(ident(child["label"]))
        target["children"].append(fresh(child))
    result = clean(out)[0]
    return result, count(result) - count(tree)


# --- a map without a model (§6.4) -------------------------------------------------------------------------------------

SENTENCE = re.compile(r"(?<=\. )|(?<=다\.)|(?<=요\.)")
LINK = re.compile(r"\[\[([^\[\]|#\n]{1,200})(?:#[^\[\]|\n]*)?(?:\|[^\[\]\n]*)?\]\]")
BOLD = re.compile(r"\*\*([^*\n]{1,40})\*\*")


def plain_text(text: str) -> str:
    text = re.sub(r"!?\[\[([^\[\]|#\n]*)[^\[\]\n]*\]\]", r"\1", text)
    text = re.sub(r"!?\[([^\[\]\n]*)\]\([^()\n]*\)", r"\1", text)
    return " ".join(re.sub(r"[`*_>#]", "", text).split())


def first_sentence(text: str) -> str:
    for line in str(text).split("\n"):
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line)
        if not (line := plain_text(line)):
            continue
        cut = [m.end() for m in re.finditer(r"\. |다\.|요\.", line)]
        return (line[:min(cut)] if cut else line).strip()[:120]
    return ""


def links_of(text: str, most: int = 5) -> list[str]:
    seen = {}
    for found in LINK.finditer(str(text)):
        seen.setdefault(ident(found[1].strip()), found[1].strip())
    return list(seen.values())[:most]


def from_units(units: list[dict], title: str, shape: str) -> dict:
    """The map made of titles and links only (§6.4). Units carry `ref`, `label`, `text`, and for notes
    `level` (heading level 0-3), `head`, `page` ({"path","title"}). Deterministic."""
    title = one_line(title) or DEFAULT_TITLE
    root = make(title)

    def branch(unit: dict, label: str | None = None) -> dict:
        return make(label or unit.get("head") or unit.get("label") or "?", first_sentence(unit.get("text", "")),
                    [unit["ref"]] if isinstance(unit.get("ref"), dict) else [])

    def related(node: dict, unit: dict) -> None:
        node["children"] += [make(f"관련: {name}", sources=node["sources"][:1]) for name in links_of(unit.get("text", ""))]

    def sections(group: list[dict], into: dict) -> None:
        heads = [u for u in group if u.get("level", 0) > 0]
        if not heads:   # no heading: the top-level list items, else the first paragraphs
            text = "\n".join(u.get("text", "") for u in group)
            items = [m[1] for m in re.finditer(r"(?m)^(?:[-*+]|\d+[.)])[ \t]+(.+)$", text)][:12]
            if not items:
                items = [plain_text(p)[:30] for p in re.split(r"\n\s*\n", text) if plain_text(p)][:8]
            ref = [group[0]["ref"]] if group and isinstance(group[0].get("ref"), dict) else []
            into["children"] += [make(plain_text(item)[:30], sources=ref) for item in items if plain_text(item)]
            return
        levels = [u["level"] for u in heads]
        top = 1 if levels.count(1) > 1 or 2 not in levels else 2
        if top not in levels:
            top = min(levels)
        into["summary"] = into["summary"] or first_sentence("\n".join(u.get("text", "") for u in group if u.get("level", 0) < top))
        current, later = None, []
        for unit in heads:
            if unit["level"] == top:
                current = branch(unit)
                later.append((current, unit))
                into["children"].append(current)
            elif unit["level"] == top + 1:
                sub = branch(unit)
                later.append((sub, unit))
                (current["children"] if current else into["children"]).append(sub)
        for node, unit in later:   # the links of a section come after its own sub-headings
            related(node, unit)

    def tail(path: str) -> str:
        return path.rsplit("/", 1)[-1]

    pages: dict = {}
    for unit in units:
        page = unit.get("page") or {}
        pages.setdefault(page.get("path") or (unit["ref"].get("path") if isinstance(unit.get("ref"), dict) else None) or "",
                         {"title": page.get("title") or "", "units": []})["units"].append(unit)
    if shape == "chat":
        for unit in units:
            asked = re.match(r"질문 \d+: (.*?)(?:\n답: |\Z)", unit.get("text", ""), re.S)
            answer = unit.get("text", "").partition("\n답: ")[2]
            node = make(plain_text(asked[1] if asked else unit.get("label", ""))[:30] or "질문", first_sentence(answer),
                        [unit["ref"]] if isinstance(unit.get("ref"), dict) else [])
            heads = [plain_text(m[1]) for m in re.finditer(r"(?m)^#{1,6}[ \t]+(.+)$", answer)]
            node["children"] = [make(h[:40]) for h in (heads or list(dict.fromkeys(BOLD.findall(answer))))[:6] if h]
            root["children"].append(node)
    elif len(pages) <= 1 or shape == "answer":
        sections(units, root)
    else:
        folders = {p.rsplit("/", 1)[0] if "/" in p else "" for p in pages}
        holders: dict = {}
        for path, page in pages.items():
            group = page["units"]
            node = make(one_line(page["title"] or tail(path).removesuffix(".md")), sources=[{"kind": "page", "path": path}] if path else [])
            heads = [u for u in group if u.get("level", 0) > 0]
            node["summary"] = first_sentence("\n".join(u.get("text", "") for u in group if not u.get("level")) or (group[0].get("text", "") if group else ""))
            if len(folders) > 1:
                wanted = 2 if any(u["level"] == 2 for u in heads) else min((u["level"] for u in heads), default=2)
                node["children"] = [branch(u) for u in heads if u["level"] == wanted]
                folder = path.rsplit("/", 1)[0] if "/" in path else ""
                holder = holders.setdefault(folder, make(tail(folder) or "위키"))
                holder["children"].append(node)
            else:
                sections(group, node)
                root["children"].append(node)
        root["children"] += list(holders.values())
    return clean({"title": title, "root": root})[0]


# --- the outline as Markdown (§9.2, §11) --------------------------------------------------------------------------------

def escaped(text: str) -> str:
    """A label as Markdown text: no link, no wikilink, no code span."""
    return re.sub(r"([\\`\[\]<>])", r"\\\1", one_line(text))


def target_of(text: str) -> str:
    return " ".join(re.sub(r"[\[\]|\\#/\x00-\x1f\x7f]", " ", str(text)).split())


def source_line(source: dict, links: bool) -> str:
    if source["kind"] == "page":
        name = target_of(source.get("title") or source["path"].rsplit("/", 1)[-1].removesuffix(".md"))
        name += f"#{target_of(source['heading'])}" if source.get("heading") else ""
        return f"[[{name}]]" if links else escaped(name)
    if source["kind"] == "chat":
        return f"대화: {escaped(source.get('title') or source['cid'])}"
    return f"`{source['source']}/{source['path']}`".replace("\n", " ")


def outline_markdown(tree: dict, node: str | None = None, links: bool = True) -> str:
    """The map as Markdown. Whole map: its summary, then a nested list (summaries after ` — `, sources in
    brackets). One branch (`node`): its summary, each child as `## label` with a nested list below, and `## 근거`."""
    def item(n: dict, depth: int, out: list) -> None:
        text = escaped(n["label"]) + (f" — {escaped(n['summary'])}" if n["summary"] else "")
        if node is None and n["sources"]:
            text += " (" + ", ".join(source_line(s, links) for s in n["sources"]) + ")"
        out.append("  " * depth + "- " + text)
        for child in n["children"]:
            item(child, depth + 1, out)

    target = tree["root"] if node is None else find(tree, node)
    if target is None:
        raise LookupError(node)
    out: list[str] = []
    if target["summary"]:
        out += [escaped(target["summary"]), ""]
    if node is None:
        for child in target["children"]:
            item(child, 0, out)
    else:
        for child in target["children"]:
            out += [f"## {escaped(child['label'])}", ""]
            if child["summary"]:
                out += [escaped(child["summary"]), ""]
            for grand in child["children"]:
                item(grand, 0, out)
            if child["children"]:
                out.append("")
        sources: list = []
        stack = [target]
        while stack:
            current = stack.pop()
            sources += [s for s in current["sources"] if s not in sources]
            stack.extend(reversed(current["children"]))
        if sources:
            out += ["## 근거", ""] + [f"- {source_line(s, links)}" for s in sources]
    return "\n".join(out).strip("\n") + "\n"


# --- the chat grammar (§5.4) --------------------------------------------------------------------------------------------

ASKED = re.compile(r"마인드\s*맵|mind\s*-?\s*map|개념\s*지도|생각\s*지도", re.I)
RULE = """[마인드맵] 사용자가 마인드맵을 요청했다. 답에 ```mindmap 블록 하나를 넣는다. 들여쓰기 목록으로 쓴다.
- 첫 줄은 `제목: …`. 그다음부터 한 줄에 항목 하나, `- 이름`. 하위 항목은 두 칸 더 들여쓴다.
- 맨 위 항목은 하나(중심 주제). 그 아래 큰 가지 3~7개, 가지마다 하위 2~5개, 깊이는 3단계 안팎.
- 이름은 20자 이내 명사구. 설명이 필요하면 바로 아래 줄에 `> 한 줄 설명`.
- 근거가 위키 노트이면 바로 아래 줄에 `@ 노트 경로#소제목`. 모르는 근거는 쓰지 않는다.
- JSON, mermaid, 선 문자로 그리지 않는다. 블록 앞에 무엇을 정리했는지 한 문장을 쓴다.
```mindmap
제목: 주문 처리
- 주문 처리
  - 접수
    > 주문서 확인과 재고 조회
    - 재고 확인
  - 출고
```
"""
FENCE = re.compile(r"^(?P<open>`{3,})[ \t]*(?P<lang>[\w-]*)[^\n]*\n(?P<body>.*?)^(?P=open)[ \t]*$", re.MULTILINE | re.DOTALL)
ALIASES = frozenset({"markmap", "mind", "mind-map", "mindmap-json", "마인드맵"})
SHAPES = (re.compile(r"^([^\s()\[\]{}]*)\(\((.*)\)\)$"), re.compile(r"^([^\s()\[\]{}]*)\{\{(.*)\}\}$"),
          re.compile(r"^([^\s()\[\]{}]*)\[(.*)\]$"), re.compile(r"^([^\s()\[\]{}]*)\((.*)\)$"))
BAD_FENCE = "읽을 수 있는 항목이 없습니다."


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the rule goes with a question that asks for a mind map, and with no other."""
    return ([RULE] if ASKED.search(str(data.get("question") or "")) else []), None, {}


def from_mermaid(body: str) -> str:
    """The lines of a Mermaid mindmap as an outline: shapes stripped, indentation kept, each line a `- ` item."""
    out, started = [], False
    for raw in body.replace("\t", "  ").split("\n"):
        text = raw.strip()
        if not text or text.startswith("%%"):
            continue
        if not started:
            started = True   # the `mindmap` line
            continue
        if text.startswith(("::icon(", ":::")):
            continue
        label = text
        for shape_ in SHAPES:
            if found := shape_.match(text):
                label = found[2]
                break
        out.append(f"{' ' * (len(raw) - len(raw.lstrip(' ')))}- {label.strip()}")
    return "\n".join(out) + "\n"


def canonical(body: str) -> bool:
    """Whether a fence's text is already as `dump` writes it (ids aside): `- ` bullets two spaces apart,
    `>` and `@` lines under their node."""
    prev, seen = -2, False
    for line in body.split("\n"):
        if not line.strip():
            continue
        if "\t" in line or "\r" in line:
            return False
        if found := re.match(r"^( *)- \S", line):
            if len(found[1]) % 2 or len(found[1]) > prev + 2:
                return False
            prev, seen = len(found[1]), True
        elif seen and (found := re.match(r"^( *)[>@] \S", line)) and len(found[1]) == prev + 2:
            continue
        elif not seen and HEADER.match(line):
            continue
        else:
            return False
    return seen


def repair_fences(text: str, asked: bool) -> tuple[str, int]:
    """(text, how many fences were mended) (§5.4): the languages models give a mind map become `mindmap`, a
    Mermaid mindmap is turned into an outline, JSON becomes an outline, an outline that is not as `dump` writes
    it is rewritten. A fence that cannot be read stays as it is."""
    fixed = 0

    def one(found: re.Match) -> str:
        nonlocal fixed
        lang, body = found["lang"].lower(), found["body"]
        origin = lang
        if lang == "mermaid":
            first = next((x.strip() for x in body.split("\n") if x.strip() and not x.strip().startswith("%%")), "")
            if first != "mindmap":
                return found[0]
            body = from_mermaid(body)
        elif lang == "json":
            if not (asked and body.lstrip()[:1] in ("{", "[")):
                return found[0]
        elif lang not in ALIASES and lang != "mindmap":
            return found[0]
        shown = body.lstrip()[:1] in ("{", "[")
        if shown:
            try:
                tree = read_reply(body)[0]
            except MapError:
                return found[0]
            made = dump(tree)
        else:
            read_ = parse(body)
            if read_ is None or count(read_[0]) < 2:
                return found[0]
            made = body if canonical(body) else dump(read_[0])
        if origin == "mindmap" and made == body:
            return found[0]
        fixed += 1
        return f"{found['open']}mindmap\n{made}{found['open']}"

    if not isinstance(text, str) or "```" not in text:
        return text, 0
    return FENCE.sub(one, text), fixed


def check_fences(text: str) -> list[dict]:
    """[{"n", "why"}] of the mindmap fences (counted among mindmap fences) that hold no map."""
    failed = []
    for n, found in enumerate(f for f in FENCE.finditer(text or "") if f["lang"].lower() == "mindmap"):
        read_ = parse(found["body"])
        if read_ is None or count(read_[0]) < 2:
            failed.append({"n": n, "why": BAD_FENCE})
    return failed


def answer_hook(project, hub, ask, found) -> dict:
    """`ctx.answer_hooks`: the mind map fences mended in the answer's text, and those that hold no map."""
    text = getattr(found, "text", "") or ""
    if "```" not in text:
        return {}
    text, fixed = repair_fences(text, bool(ASKED.search(str(getattr(ask, "question", "") or ""))))
    if fixed:
        found.text = text
    failed = check_fences(text)
    return {"mindmap_check": {"fixed": fixed, "failed": failed}} if fixed or failed else {}
