"""The shared hierarchical organiser: a folder tree of up to three levels (대분류 > 중분류 > 소분류) for any of the
sidebar trees (대화, 위키, 자료 분류, 대시보드), built from what the items already say, then named, previewed and
applied through `autoorg` (one journaled batch, undoable, every safety rule of `autoorg.apply`).

1. Features, no model: each item's words (title, tags, the start of its text: `autoorg.tokens`), its kind for the
   tree (`Item.facet`: a source's class from `srcclass`), the host of a source, the year it was made. A tree may add
   more through `TreeAdapter.features`.
2. Divisive grouping per level (`_split`): at each folder the family of features that best divides the items is
   chosen (a source tree tries kind, then host, then words; the others words, then year); words are picked greedily
   by how many items they cover, so the six topics of 200 notes come out first and their subtopics one level down.
   Shape rules: a folder needs `min_group` items (default 3), at most `fanout` (default 12) folders at one level (the
   rest go to '기타'), at most `depth` levels in all (3), a folder with one sub-folder and nothing else is folded into
   it, a split that leaves more than 80% in one folder is tried again without that word.
3. Stable names, little churn: a proposed folder that matches one of the person's folders (the same name or most of
   the same items) IS that folder; an item already where it would go stays; an item the person put somewhere by hand
   is shown but not moved unless they tick it; unfiled items go first to existing folders the rules are sure of.
4. Names: the feature's own word ('매출', 'Git 저장소', 'wiki.example.com'); with a model, one call per proposal names
   or refines the new folders from a compact table (folder key, 5 sample titles; never bodies), checked strictly.
5. Guards: more than 80% of a mixed set in one folder, or more than half of the new folders with fewer than
   `min_group` items, reshapes once with larger groups and otherwise says so in the proposal.

`propose` gives a `Structure` (the tree for the preview and the operations); `to_plan` turns it plus the person's
edits (unticked moves and folders, renames, merges, hand-placed items ticked) into an `autoorg.Plan`.
"""
from __future__ import annotations

import datetime as dt
import math
import re
import secrets
from collections import Counter
from dataclasses import dataclass, field

from . import autoorg
from .autoorg import Item, OrganiseError, Plan, View, check_name, name_similarity, norm, short, tokens

DEPTH, MIN_GROUP, FANOUT = 3, 3, 12
GRAIN = {0: (5, 0.5), 1: (4, 0.75), 2: (3, 1.0), 3: (3, 1.5), 4: (2, 2.2)}  # granularity -> (min group, width factor)
DOMINANT, COVER = 0.8, 0.9
CROWD = {0: 24, 1: 16, 2: 12, 3: 8, 4: 6}  # direct items of a folder of the person's before it is divided
REUSE_NAME, REUSE_OVERLAP = 0.8, 0.5
OTHER = "기타"
LISTED = 200  # items listed under one folder in the preview


# --- features ---------------------------------------------------------------------------------------------------------

FAMILIES = {"sources": ("facet", "host", "word"), "chats": ("word", "year"), "wiki": ("word", "year"),
            "dashboards": ("word", "year")}
SHOWN = {"facet": lambda v: v, "host": lambda v: v, "word": lambda v: v, "year": lambda v: f"{v}년"}


def _year(text: str) -> str:
    match = re.match(r"((?:19|20)\d{2})-\d{2}", str(text or ""))
    return match.group(1) if match else ""


def features_of(item: Item, tree: str, facet_names: dict[str, str] | None = None) -> dict[str, set[str]]:
    """family -> values. Words leave out digits and the item kind's own word."""
    words = set(tokens(item.title)) | {w for t in item.tags for w in tokens(t)}
    words |= set(tokens(str(item.text)[:300])) if tree != "sources" else set()
    out = {"word": {w for w in words if not w.isdigit() and len(w) >= 2}}
    out["order"] = {}
    for n, w in enumerate(tokens(item.title)):
        out["order"].setdefault(w, n)
    if item.facet:
        out["facet"] = {(facet_names or {}).get(item.facet, item.facet)}
    host = re.search(r"호스트 ([\w.-]+)", str(item.text)) if tree == "sources" else None
    if host:
        out["host"] = {host.group(1)}
    year = _year(item.updated)
    if year:
        out["year"] = {year}
    return out


# --- the proposed tree ------------------------------------------------------------------------------------------------

@dataclass
class Node:
    name: str
    reason: str = ""
    items: list[str] = field(default_factory=list)  # item ids that end directly here
    children: list["Node"] = field(default_factory=list)
    folder: str | None = None  # the person's folder this is (reused), None for a new one
    key: str = ""
    feature: tuple[str, str] | None = None  # (family, value) that made it

    def all_items(self) -> list[str]:
        return [*self.items, *(i for c in self.children for i in c.all_items())]

    def walk(self, level: int = 1):
        yield self, level
        for child in self.children:
            yield from child.walk(level + 1)


@dataclass
class Structure:
    id: str
    tree: str
    depth: int
    granularity: int
    roots: list[Node]
    target: dict[str, str | None]  # item id -> node key (or None: unfiled)
    hand: set[str]
    reasons: dict[str, str]
    guard: dict | None = None
    notes: list[str] = field(default_factory=list)
    model: str | None = None


def _partition(ids: list[str], feats: dict, family: str, n_min: int, width: float, used: set,
               names_seen: set, single: bool = False, cap: float = DOMINANT) -> tuple[list[tuple[tuple[str, str], list[str]]], list[str]] | None:
    """Groups of `ids` by one family: [((family, value), ids)], and the ids left over. None when the family does not
    divide them into at least two groups of n_min."""
    n = len(ids)
    if family in ("facet", "host", "year"):
        groups: dict[str, list[str]] = {}
        rest = []
        for iid in ids:
            values = sorted(feats[iid].get(family, ()))
            (groups.setdefault(values[0], []) if values else rest).append(iid)
        least = 1 if family == "facet" else n_min  # a tree's own kinds are meaningful even for one item
        good = [(v, g) for v, g in groups.items() if len(g) >= least]
        rest += [i for v, g in groups.items() if len(g) < least for i in g]
        if len(good) < 2 and not (family == "facet" and good and rest):
            return None
        good.sort(key=lambda vg: (-len(vg[1]), vg[0]))
        return [((family, v), g) for v, g in good], rest
    # words: greedy by coverage of what is not yet covered
    want = max(2, min(FANOUT, round(math.sqrt(n) * width)))
    df = Counter(w for iid in ids for w in feats[iid].get("word", ()))
    candidates = {w: c for w, c in df.items() if n_min <= c <= cap * n and ("word", w) not in used
                  and not any(name_similarity(w, s) >= REUSE_NAME for s in names_seen)}
    if not candidates:
        return None
    covered: set[str] = set()
    chosen: list[tuple[str, list[str]]] = []
    holders = {w: [i for i in ids if w in feats[i].get("word", ())] for w in candidates}
    # Among words that cover as many, the one that comes first in the titles names the topic ('강아지 사료': 강아지).
    place = {w: sum(feats[i].get("order", {}).get(w, 9) for i in holders[w]) / len(holders[w]) for w in candidates}
    while len(chosen) < want:
        best, gain = None, 0
        for w in sorted(candidates):
            new = sum(1 for i in holders[w] if i not in covered)
            if new > gain or (new == gain and best is not None and place[w] < place[best]):
                best, gain = w, new
        if best is None or gain < n_min:
            break
        group = [i for i in holders[best] if i not in covered]
        chosen.append((best, group))
        covered.update(group)
        candidates.pop(best)
        if len(covered) >= COVER * n:
            break
    if len(chosen) < 2 and not (single and chosen):  # one group is a folder only for the unfiled at the top
        return None
    rest = [i for i in ids if i not in covered]
    return [(("word", w), g) for w, g in chosen], rest


def _reason(feature: tuple[str, str], count: int) -> str:
    family, value = feature
    return {"facet": f"같은 종류({value}) {count}개", "host": f"같은 호스트({value}) {count}개",
            "word": f"제목에 ‘{value}’ 이(가) 있는 항목 {count}개", "year": f"{value}년에 만든 항목 {count}개"}[family]


def _split(ids: list[str], feats: dict, families: tuple, level: int, depth: int, n_min: int, width: float,
           used: set, forced: set, path: str) -> Node:
    node = Node(name="", items=list(ids))
    if level > depth or (len(ids) < (n_min if level == 1 else 2 * n_min) and path not in forced
                         and not (level == 1 and "facet" in families)):
        return node
    tries = [(family, DOMINANT) for family in families]
    if level == 1:  # a few unfiled items that all share one word are one new folder
        tries.append(("word", 1.0))
    for family, cap in tries:
        found = _partition(ids, feats, family, n_min, width, used, set(), single=level == 1, cap=cap)
        if not found:
            continue
        groups, rest = found
        biggest = max(len(g) for _, g in groups)
        if biggest > DOMINANT * len(ids) and family == "word" and len(groups) > 1:  # one word covers nearly all
            again = _partition(ids, feats, family, n_min, width, used | {groups[0][0]}, set())
            if again:
                groups, rest = again
        children = []
        keep = groups if len(groups) <= FANOUT else groups[:FANOUT - 1]  # the rest share one '기타'
        for feature, group in keep:
            name = SHOWN[feature[0]](feature[1])
            child = _split(group, feats, families, level + 1, depth, n_min, width, used | {feature},
                           forced, f"{path} / {name}" if path else name)
            child.name, child.feature, child.reason = name, feature, _reason(feature, len(group))
            children.append(child)
        overflow = [i for _, g in groups[len(keep):] for i in g]
        rest = rest + overflow
        if len(rest) >= n_min and children and len(children) < FANOUT and family != "facet" and len(rest) < len(ids):
            children.append(Node(name=OTHER, items=rest, reason=f"어느 묶음에도 들지 않은 항목 {len(rest)}개"))
            rest = []
        node.items, node.children = rest, children
        return node if level == 1 else _fold(node)  # level 1 is the place itself, never folded away
    return node


def _fold(node: Node) -> Node:
    """A folder with one sub-folder and nothing of its own is that sub-folder's content."""
    if len(node.children) == 1 and not node.items:
        only = node.children[0]
        node.items, node.children = only.items, only.children
    return node


# --- the person's folders ---------------------------------------------------------------------------------------------

def _reuse(nodes: list[Node], parent: str | None, view: View, used: set[str]) -> None:
    """A proposed folder that is one of the person's folders under the same parent (by name or by most of the same
    items) takes its id and its name."""
    existing = [f for f in view.folders.values() if f.parent == parent and not f.system and f.id != view.inbox]
    for node in nodes:
        mine = set(node.all_items())
        best, score = None, 0.0
        for folder in existing:
            if folder.id in used:
                continue
            held = {i.id for i in view.items.values() if i.parent == folder.id or (i.parent and folder.id in view.above(i.parent))}
            overlap = len(mine & held) / len(mine | held) if mine | held else 0.0
            named = name_similarity(node.name, folder.name) if node.name else 0.0
            value = max(named if named >= REUSE_NAME else 0.0, overlap if overlap >= REUSE_OVERLAP else 0.0)
            if value > score:
                best, score = folder, value
        if best is not None:
            used.add(best.id)
            node.folder, node.name = best.id, best.name
        _reuse(node.children, node.folder if node.folder else "\0new", view, used)


# --- building a proposal ------------------------------------------------------------------------------------------------

def propose(adapter, view: View, state: dict, *, depth: int = DEPTH, granularity: int = 2, split=(), ask=None,
            model_label: str | None = None, embed=None) -> Structure:
    """The proposed tree for the whole tree `view`. Nothing changes."""
    if depth not in (1, 2, 3):
        raise OrganiseError(400, "단계는 1, 2, 3 중 하나입니다.")
    if granularity not in GRAIN:
        raise OrganiseError(400, "크기는 0~4 입니다.")
    n_min, width = GRAIN[granularity]
    tree = adapter.tree
    items = [i for i in view.items.values() if not i.readonly]
    movable = {i.id for i in items if autoorg.movable(i, state, view) is None}
    hand = {i.id for i in items if i.key in state.get("user_placed", {}) and not i.readonly and not i.busy
            and i.key not in state.get("locked", {})}
    sure = adapter.preclassify([view.items[i] for i in movable], view, state) if movable else {}
    from . import srcclass
    facet_names = srcclass.CLASSES if tree == "sources" else {}
    feats = {i.id: features_of(i, tree, facet_names) for i in items}
    families = FAMILIES.get(tree, ("word", "year"))
    forced = {str(p) for p in split}

    result = Structure("s" + secrets.token_hex(5), tree, depth, granularity, [], {}, hand, {})
    for attempt in range(3):
        roots = _build(view, state, items, movable | hand, feats, families, depth, n_min, width, forced, sure,
                       CROWD[granularity], hand)
        guard = _shape_guard(roots, view, n_min, len(movable))
        if guard is None or attempt == 2 or n_min >= 6:
            break
        n_min += 1  # reshape once or twice with larger groups
    result.roots = roots
    if guard:
        result.guard = guard
    _keys(result)
    _targets(result, view, movable, sure)
    if ask is not None and _name_with_model(result, view, ask):
        result.model = model_label or "AI"
    return result


def _build(view, state, items, free: set, feats, families, depth, n_min, width, forced, sure, crowd,
           hand: set = frozenset()) -> list[Node]:
    """Per place in the existing tree: unfiled items into a new structure; a crowded folder into sub-folders."""
    roots: list[Node] = []
    used: set[str] = set()
    # Unfiled items the rules are sure of go where the rules say; the rest are grouped.
    # The person's hand-placed items join the grouping (shown, not moved unless ticked); unfiled ones are grouped.
    unfiled = [i.id for i in items if (view.unfiled(i) and i.id in free) or i.id in hand]
    to_existing: dict[str, list[str]] = {}
    scorer = autoorg.Scorer(view, state) if view.folders else None
    for iid in list(unfiled):
        pre = sure.get(iid)
        target = pre["to"] if pre and pre.get("confidence", 0) >= autoorg.ASSIGN else None
        if target not in view.folders and scorer is not None:  # a folder whose name the title carries
            found, _, _, _ = scorer.decide(view.items[iid])
            target = found
        if iid in hand and target == view.items[iid].parent:  # where the person put it: shown in the grouping
            continue
        if target in view.folders:
            to_existing.setdefault(target, []).append(iid)
            unfiled.remove(iid)
    top = _split(unfiled, feats, families, 1, depth, n_min, width, set(), forced, "")
    roots = top.children
    _reuse(roots, None, view, used)
    # Existing folders keep their place; their direct movable items may be split into sub-folders.
    for folder in sorted(view.folders.values(), key=lambda f: (view.depth(f.id), f.name)):
        if folder.system or folder.id == view.inbox:
            continue
        level = view.depth(folder.id)
        direct = [i.id for i in items if i.parent == folder.id and i.id in free and i.id not in hand]
        room = depth - level
        # Only a crowded folder is divided (no churn): more than `crowd` items of its own, or asked for.
        if room >= 1 and len(direct) >= 2 * n_min and (len(direct) > crowd or view.path(folder.id) in forced):
            inner = _split(direct, feats, families, level + 1, depth, n_min, width, set(), forced, view.path(folder.id))
            if inner.children:
                holder = Node(name=folder.name, folder=folder.id, children=inner.children, items=inner.items,
                              reason="지금 폴더")
                _reuse(holder.children, folder.id, view, used)
                roots.append(holder)
        if folder.id in to_existing:
            roots.append(Node(name=folder.name, folder=folder.id, items=to_existing[folder.id], reason="규칙으로 확실한 곳"))
    leftover = top.items
    if leftover:
        roots.append(Node(name="미분류", key="__inbox__", items=leftover, reason="어울리는 묶음이 없어 그대로"))
    return _merge_same(roots)


def _merge_same(roots: list[Node]) -> list[Node]:
    """Two proposals for the same existing folder become one."""
    out: dict[str, Node] = {}
    rest = []
    for node in roots:
        if node.folder is None:
            rest.append(node)
            continue
        if node.folder in out:
            out[node.folder].items += node.items
            out[node.folder].children += node.children
        else:
            out[node.folder] = node
    return [*rest, *out.values()]


def _shape_guard(roots: list[Node], view: View, n_min: int, moving: int) -> dict | None:
    # folders of the tree's own kinds (a source's class) are meaningful even when small: not counted
    new = [n for root in roots for n, _ in root.walk() if n.folder is None and n.key != "__inbox__"
           and not (n.feature and n.feature[0] == "facet")]
    if not new:
        return None
    small = [n for n in new if len(n.all_items()) < n_min]
    if len(new) >= 4 and len(small) > len(new) / 2:
        return {"kind": "fragmented", "text": f"새 폴더 {len(new)}개 중 {len(small)}개가 {n_min}개보다 작아 묶음을 크게 다시 나눴습니다."}
    sizes = [len(r.all_items()) for r in roots if r.key != "__inbox__"]
    total = sum(sizes)
    if total >= 5 and len(sizes) >= 1 and max(sizes) > DOMINANT * total and len(roots) > 1:
        biggest = max((r for r in roots if r.key != "__inbox__"), key=lambda r: len(r.all_items()))
        if biggest.feature is None or biggest.feature[0] == "word":
            return {"kind": "one_folder", "text": f"항목의 {round(100 * max(sizes) / total)}%가 ‘{biggest.name}’ 한 곳에 모여 "
                                                  "아래 단계로 더 나눴습니다. 맞지 않으면 크기를 더 잘게 바꾸세요."}
    return None


def _keys(result: Structure) -> None:
    for root in result.roots:
        for node, _ in root.walk():
            if not node.key:
                node.key = node.folder or "@" + secrets.token_hex(4)


def _targets(result: Structure, view: View, movable: set, sure: dict) -> None:
    """Where each item ends and why: the rule's reason for a source's kind, else the words along the path."""
    def walk(node: Node, trail: list):
        here = [*trail, node.feature] if node.feature else trail
        for iid in node.items:
            result.target[iid] = None if node.key == "__inbox__" else node.key
            pre = sure.get(iid)
            words = [f"‘{v}’" for f, v in here if f == "word"]
            other = [SHOWN[f](v) for f, v in here if f in ("host", "year")]
            if pre and (node.reason == "규칙으로 확실한 곳" or any(f == "facet" for f, _ in here)):
                why = pre["reason"] + (f" · {', '.join(other)}" if other else "") + (f" · 제목 {' › '.join(words)}" if words else "")
            elif words or other:
                why = " · ".join(filter(None, [f"제목에 {' › '.join(words)}" if words else "", ", ".join(other)]))
            else:
                why = node.reason
            result.reasons[iid] = short(why, 60)
        for child in node.children:
            walk(child, here)
    for root in result.roots:
        walk(root, [])


# --- naming with the model ----------------------------------------------------------------------------------------------

def _name_with_model(result: Structure, view: View, ask) -> bool:
    """One request names the new folders: the format of `autoorg.NAMES` (groups of up to 8 titles, each with an
    excerpt of at most 80 characters, redacted by `autoorg.excerpt_of`), checked strictly; a name that is refused
    keeps the rules' word."""
    new = [(node, parent) for root in result.roots for node, parent in _with_parents(root, None)
           if node.folder is None and node.key != "__inbox__" and node.name != OTHER
           and not (node.feature and node.feature[0] in ("facet", "host"))][:60]  # a kind or a host keeps its name
    if not new:
        return False
    lines = []
    for n, (node, _) in enumerate(new):
        for iid in node.all_items()[:8]:
            item = view.items.get(iid)
            if item is not None:
                excerpt = autoorg.excerpt_of(item)[:80]
                lines.append(f"g{n} | {autoorg.title_out(item)}" + (f" | {excerpt}" if excerpt else ""))
    taken = sorted({f.name for f in view.folders.values()})
    style = ""
    block_a, _ = autoorg.fenced("기존 폴더", taken)
    block_b, _ = autoorg.fenced("묶음", lines)
    try:
        reply = ask(autoorg.NAMES.format(name=autoorg.MAX_NAME, style=style) + block_a + block_b)
    except Exception as exc:  # the rules' names stand
        result.notes.append(short(f"AI에게 이름을 묻지 못했습니다: {exc}", 120))
        return False
    data = autoorg.parse_json(reply)
    given = data.get("names") if isinstance(data, dict) and isinstance(data.get("names"), dict) else {}
    dated = autoorg.uses_dates(view)
    bad = 0
    names = set(taken)
    for n, (node, parent) in enumerate(new):
        wanted = given.get(f"g{n}")
        if wanted is None:
            continue
        try:
            name = check_name(wanted, dated)
        except OrganiseError:
            bad += 1
            continue
        siblings = [c.name for c in (parent.children if parent else result.roots) if c is not node]
        if any(name_similarity(name, s) >= REUSE_NAME for s in [*siblings, *names]) or norm(name) in autoorg.CATCH_ALL:
            bad += 1
            continue
        node.name = name
        names.add(name)
    if bad:
        result.notes.append(f"AI가 붙인 이름 {bad}개는 확인되지 않아 규칙의 이름을 썼습니다.")
    return True


def _with_parents(node: Node, parent: Node | None):
    yield node, parent
    for child in node.children:
        yield from _with_parents(child, node)


# --- the preview and the plan ---------------------------------------------------------------------------------------

def view_of(result: Structure, view: View) -> dict:
    """What the preview shows: before and after trees, the counts, the guard."""
    ops = _ops(result, view, {"include_hand": result.hand})
    moves = [o for o in ops if o["kind"] == "move"]
    op_of = {o["item"]: o["op"] for o in moves}

    def item_row(iid: str, node_path: str) -> dict:
        item = view.items[iid]
        frm = view.path(item.parent) if not view.unfiled(item) else "미분류"
        move = iid in op_of
        return {"id": iid, "title": item.title, "from": frm, "move": move, "hand": iid in result.hand,
                "reason": result.reasons.get(iid, ""), "op": op_of.get(iid, "")}

    def node_row(node: Node, path: str) -> dict:
        here = f"{path} / {node.name}" if path else node.name
        ids = node.items
        return {"key": node.key, "name": node.name, "path": here, "existing": node.folder is not None or node.key == "__inbox__",
                "new": node.folder is None and node.key != "__inbox__", "reason": node.reason, "count": len(ids),
                "total": len(node.all_items()), "children": [node_row(c, here) for c in node.children],
                "items": [item_row(i, here) for i in ids[:LISTED]], "more": max(0, len(ids) - LISTED)}

    after = [node_row(n, view.path(view.folders[n.folder].parent) if n.folder and view.folders[n.folder].parent else "")
             for n in result.roots]

    def before_row(fid: str | None, name: str) -> dict:
        kids = sorted((f for f in view.folders.values() if f.parent == fid and not f.system), key=lambda f: f.name)
        direct = [i for i in view.items.values() if (i.parent == fid if fid else view.unfiled(i))]
        return {"key": fid or "__inbox__", "name": name, "path": view.path(fid) if fid else name, "existing": True,
                "new": False, "reason": "", "count": len(direct), "total": len(direct), "items": [],
                "more": len(direct), "children": [before_row(k.id, k.name) for k in kids] if fid else []}
    before = [before_row(f.id, f.name) for f in sorted(view.folders.values(), key=lambda f: f.name)
              if f.parent is None and not f.system]
    before.append(before_row(None, "미분류"))
    held = sum(1 for i in result.hand if result.target.get(i) not in (None, view.items[i].parent) and i in view.items)
    unchanged = sum(1 for i in view.items.values() if i.id not in op_of)
    new_folders = sum(1 for o in _ops(result, view, {}) if o["kind"] == "create_folder")
    return {"id": result.id, "tree": result.tree, "depth": result.depth, "granularity": result.granularity,
            "model": result.model, "guard": result.guard, "notes": result.notes,
            "summary": {"moves": sum(1 for o in moves if not o.get("hand")), "new_folders": new_folders,
                        "unchanged": unchanged, "held": held},
            "before": before, "after": after}


def _ops(result: Structure, view: View, edits: dict) -> list[dict]:
    """create_folder and move operations for the (edited) tree, parents before children."""
    skip = set(edits.get("skip") or [])
    off = set(edits.get("skip_folders") or [])
    rename = dict(edits.get("rename") or {})
    merge = dict(edits.get("merge") or {})
    include_hand = set(edits.get("include_hand") or [])

    def into(key):
        seen = set()
        while key in merge and key not in seen:
            seen.add(key)
            key = merge[key]
        return key

    ops: list[dict] = []
    made: dict[str, str] = {}  # node key -> folder id or ref

    def place(node: Node, parent: str | None):
        key = into(node.key)
        if node.key == "__inbox__":
            target = None
        elif key != node.key:
            target = made.get(key, key if key in view.folders else None)
        elif node.folder is not None:
            target = node.folder
            if node.key in rename and rename[node.key] != view.folders[node.folder].name:
                ops.append({"kind": "rename_folder", "folder": node.folder, "name": rename[node.key],
                            "reason": "직접 바꾼 이름", "approved": True})
        elif node.key in off:
            target = parent  # its items and children go one level up
        else:
            name = rename.get(node.key, node.name)
            ops.append({"kind": "create_folder", "ref": node.key, "name": name, "parent": parent, "reason": short(node.reason)})
            target = node.key
        made[node.key] = target
        for iid in node.items:
            item = view.items.get(iid)
            if item is None or target == (item.parent if not view.unfiled(item) else None):
                continue
            if target is None and not view.unfiled(item):  # a filed item is never sent back to 미분류
                continue
            if iid in result.hand and iid not in include_hand:
                continue
            if iid not in result.hand and autoorg.movable(item, {"locked": {}, "user_placed": {}, "folders": {}}, view):
                continue
            ops.append({"kind": "move", "item": iid, "key": item.key, "title": item.title, "from": item.parent,
                        "to": target, "reason": result.reasons.get(iid, "") or short(node.reason),
                        "by": "rules" if result.model is None else "model", "hand": iid in result.hand})
        for child in node.children:
            place(child, target if node.key != "__inbox__" else None)

    for root in result.roots:
        parent = view.folders[root.folder].parent if root.folder else None
        place(root, parent)
    while True:  # a new folder nothing ends in (no move, no new folder inside) is not made
        needed = {o["to"] for o in ops if o["kind"] == "move"} | {o.get("parent") for o in ops if o["kind"] == "create_folder"}
        empty = [o for o in ops if o["kind"] == "create_folder" and o["ref"] not in needed]
        if not empty:
            break
        ops = [o for o in ops if o not in empty]
    for n, op in enumerate(ops, 1):
        op["op"] = f"o{n}"
    for op in ops:  # the op id of a skipped move
        if op["kind"] == "move" and op["op"] in skip:
            op["skip"] = True
    return ops


def to_plan(result: Structure, view: View, edits: dict, mode: str = "suggest") -> Plan:
    """The person's edited proposal as a Plan for `autoorg.apply`."""
    for name in (edits.get("rename") or {}).values():
        check_name(name, True)
    # op ids in `skip` are those of the unedited proposal; map them to items first
    base = {o["op"]: o["item"] for o in _ops(result, view, {"include_hand": result.hand}) if o["kind"] == "move"}
    skipped_items = {base[o] for o in edits.get("skip") or [] if o in base}
    ops = [o for o in _ops(result, view, {**edits, "skip": []})
           if not (o["kind"] == "move" and o["item"] in skipped_items)]
    plan = Plan(result.tree, "manual", mode, model=result.model)
    for op in ops:
        op.pop("skip", None)
        op.pop("hand", None)
        plan.add(op)
    plan.snapshot = {i.key: autoorg.mark_of(i) for i in view.items.values()}
    return plan


# --- stored proposals -------------------------------------------------------------------------------------------------

def _dump(node: Node) -> dict:
    return {"name": node.name, "reason": node.reason, "items": node.items, "folder": node.folder, "key": node.key,
            "feature": list(node.feature) if node.feature else None, "children": [_dump(c) for c in node.children]}


def _load(data: dict) -> Node:
    return Node(name=data["name"], reason=data.get("reason", ""), items=list(data.get("items") or []),
                folder=data.get("folder"), key=data.get("key", ""),
                feature=tuple(data["feature"]) if data.get("feature") else None,
                children=[_load(c) for c in data.get("children") or []])


def dump(result: Structure, view: View) -> dict:
    return {"id": result.id, "tree": result.tree, "depth": result.depth, "granularity": result.granularity,
            "roots": [_dump(r) for r in result.roots], "target": result.target, "hand": sorted(result.hand),
            "reasons": result.reasons, "guard": result.guard, "notes": result.notes, "model": result.model,
            "snapshot": {i.key: autoorg.mark_of(i) for i in view.items.values()},
            "at": dt.datetime.now().isoformat(timespec="seconds")}


def load(data: dict) -> Structure:
    return Structure(data["id"], data["tree"], data["depth"], data["granularity"], [_load(r) for r in data["roots"]],
                     dict(data.get("target") or {}), set(data.get("hand") or []), dict(data.get("reasons") or {}),
                     data.get("guard"), list(data.get("notes") or []), data.get("model"))


# --- running it -------------------------------------------------------------------------------------------------------

def structure(adapter, store, *, depth: int = DEPTH, granularity: int = 2, split=(), ask=None,
              model_label: str | None = None, embed=None, now: float | None = None) -> dict:
    """Propose (and keep) a new structure for the tree; gives what the preview shows. Nothing in the tree changes."""
    with autoorg.tree_lock(store.dir, adapter.tree):
        state = store.state(adapter.tree)
        autoorg.observe(adapter, store, now, state)
        store.save_state(adapter.tree, state)
        view = View.read(adapter)
        result = propose(adapter, view, state, depth=depth, granularity=granularity, split=split, ask=ask,
                         model_label=model_label, embed=embed)
        store.save_structure(adapter.tree, dump(result, view))
        return view_of(result, view)


def check_edits(edits) -> dict:
    """The preview's edits, checked: {skip, skip_folders, rename, merge, include_hand}."""
    if not isinstance(edits, dict):
        raise OrganiseError(400, "edits 형식이 잘못되었습니다.")
    out = {}
    for key in ("skip", "skip_folders", "include_hand"):
        value = edits.get(key) or []
        if not (isinstance(value, list) and len(value) <= 20000 and all(isinstance(v, str) and len(v) <= 400 for v in value)):
            raise OrganiseError(400, f"{key}: 문자열 목록이어야 합니다.")
        out[key] = value
    for key in ("rename", "merge"):
        value = edits.get(key) or {}
        if not (isinstance(value, dict) and len(value) <= 2000
                and all(isinstance(k, str) and isinstance(v, str) and len(k) <= 400 and len(v) <= 400 for k, v in value.items())):
            raise OrganiseError(400, f"{key}: 문자열 매핑이어야 합니다.")
        out[key] = value
    out["rename"] = {k: check_name(v, True) for k, v in out["rename"].items()}
    return out


def apply_structure(adapter, store, sid: str, edits: dict, now: float | None = None, gate=None) -> dict:
    """The kept proposal with the person's edits, applied as one batch (journal, undo, every recheck of `apply`)."""
    edits = check_edits(edits)
    with autoorg.tree_lock(store.dir, adapter.tree):
        stored = store.structure(adapter.tree)
        if not stored or stored.get("id") != sid:
            raise OrganiseError(409, "이 제안은 더 이상 없습니다. 다시 만드세요.", "stale")
        result = load(stored)
        state = store.state(adapter.tree)
        autoorg.observe(adapter, store, now, state)
        view = View.read(adapter)
        plan = to_plan(result, view, edits)
        plan.snapshot = dict(stored.get("snapshot") or plan.snapshot)
        for iid in edits.get("include_hand") or []:  # the person ticked an item they had placed: it may move now
            item = view.items.get(iid)
            if item is not None and iid in result.hand:
                state["user_placed"].pop(item.key, None)
        done = autoorg.apply(adapter, store, plan, now=now, state=state, gate=gate)
        store.save_state(adapter.tree, state)
        store.save_structure(adapter.tree, None)
        out = autoorg.summary(done)
        out["batch"] = done["id"]
        out["failed"], out["skipped"] = done["failed"], done["skipped"]
        return out
