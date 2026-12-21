// 폴더 구조 다시 짜기: the preview of a multi-level folder proposal (대화, 위키, 자료 분류, 대시보드 share it).
// The server proposes (POST /{tree}/structure); the person edits ticks, names and merges here; one apply sends the
// edits (POST /{tree}/structure/apply) and the caller shows the usual 되돌리기 toast. The pure functions on top
// (summaryOf, applyBody, visibleTree, checkName ...) hold every rule and are tested in a bare JavaScript engine;
// nothing touches the page until openStructure() runs. Text from the server only ever goes in as text nodes.
import { h, icon, fill, btn, busy, callout, openDialog, openMenu, num } from "./ui.js";

export const NAMES = { chats: "대화", wiki: "위키", sources: "자료 분류", dashboards: "대시보드" };
export const NAME_MAX = 30;
export const INBOX = "__inbox__";
const ITEMS_FIRST = 50;   // items shown per folder before "N개 더 보기"
const DEBOUNCE_MS = 300;
const LEVELS_MAX = 5;     // ot-d1 .. ot-d5 exist in the stylesheet

// --- pure part: the edit state and what follows from it -----------------------------------------------------------------
// edits = { ticks: {itemId: bool}, off: {folderKey: true}, rename: {key: name}, merge: {key: intoKey} }

export const newEdits = () => ({ ticks: {}, off: {}, rename: {}, merge: {} });

// A new folder name: 1 to 30 characters, no "/". Returns { ok, name, error }.
export function checkName(text) {
  const name = String(text ?? "").trim();
  const length = [...name].length;
  if (!length) return { ok: false, name, error: "이름을 입력하세요." };
  if (name.includes("/")) return { ok: false, name, error: "이름에는 /를 쓸 수 없습니다." };
  if (length > NAME_MAX) return { ok: false, name, error: `이름은 ${num(NAME_MAX)}자까지 쓸 수 있습니다.` };
  return { ok: true, name, error: "" };
}

// An item moves when it can move and is ticked; a hand-placed item is unticked until the person ticks it.
export function itemTicked(item, edits) {
  if (!item?.move) return false;
  const given = edits?.ticks?.[item.id];
  return given === undefined ? !item.hand : !!given;
}

const folderOff = (node, edits) => !!node.new && !!edits?.off?.[node.key];

// Every node of a list of trees, in tree order.
function flat(list, out = []) {
  for (const node of list || []) { out.push(node); flat(node.children, out); }
  return out;
}

// Where a node ends up when merges are followed (a chain A -> B -> C ends at C). A loop, an unknown or the 미분류 target
// leaves the node where it is.
function destination(key, merge, known) {
  const seen = new Set([key]);
  let at = key;
  while (merge?.[at]) {
    const next = merge[at];
    if (!known.has(next) || next === INBOX || key === INBOX || seen.has(next)) return key;
    seen.add(next);
    at = next;
  }
  return at;
}

// The tree as it will look: names changed, merged folders folded into their target (items and children), and
// (unless keepSkipped) an unticked new folder replaced by its children. Nodes get `path`, `level`, `skipped`,
// `merged` (names folded in), `srcPath` (the server's path, for "더 잘게 나누기") and `total` recomputed.
export function visibleTree(after, edits = {}, { keepSkipped = false } = {}) {
  const known = new Map(flat(after).map((node) => [node.key, node]));
  const merge = edits.merge || {};
  const where = new Map([...known.keys()].map((key) => [key, destination(key, merge, known)]));
  const folded = new Map();
  for (const [key, to] of where) if (to !== key) folded.set(to, [...(folded.get(to) || []), known.get(key)]);
  const nameOf = (node) => edits.rename?.[node.key] ?? node.name;

  const build = (node, trail) => {
    const parts = [node, ...(folded.get(node.key) || [])];
    const next = new Set(trail).add(node.key);
    const kids = parts.flatMap((part) => part.children || [])
      .filter((kid) => where.get(kid.key) === kid.key && !next.has(kid.key))
      .map((kid) => build(kid, next));
    return {
      key: node.key, name: nameOf(node), srcName: node.name, srcPath: node.path, existing: !!node.existing, new: !!node.new,
      reason: node.reason || "", skipped: folderOff(node, edits),
      merged: parts.slice(1).map(nameOf),
      count: parts.reduce((sum, part) => sum + (Number.isFinite(part.count) ? part.count : (part.items || []).length), 0),
      more: parts.reduce((sum, part) => sum + (part.more || 0), 0),
      items: parts.flatMap((part) => part.items || []), children: kids, total: 0, path: "", level: 1,
    };
  };
  const lift = (list) => list.flatMap((node) => {
    const children = lift(node.children);
    return node.skipped && !keepSkipped ? children : [{ ...node, children }];
  });
  const finish = (list, parent, level) => list.map((node) => {
    const path = node.key === INBOX ? node.name : parent ? `${parent} / ${node.name}` : node.name;
    const children = finish(node.children, path, level + 1);
    const own = node.skipped && !keepSkipped ? 0 : node.count;
    return { ...node, path, level, children, total: own + children.reduce((sum, kid) => sum + kid.total, 0) };
  });
  const roots = (after || []).filter((node) => where.get(node.key) === node.key).map((node) => build(node, new Set()));
  return finish(lift(roots), "", 1);
}

// moves, new_folders, unchanged, held of the tree with the current ticks. A skipped (unticked) new folder moves nothing
// of its own and is not created; its children still count.
export function summaryOf(after, edits = {}) {
  const sum = { moves: 0, new_folders: 0, unchanged: 0, held: 0 };
  const walk = (list) => {
    for (const node of list) {
      if (node.new && !node.skipped) sum.new_folders += 1;
      for (const item of node.items) {
        if (item.move && !node.skipped && itemTicked(item, edits)) sum.moves += 1;
        else if (item.hand && item.move) sum.held += 1;
        else sum.unchanged += 1;
      }
      walk(node.children);
    }
  };
  walk(visibleTree(after, edits, { keepSkipped: true }));
  return sum;
}

export function summaryText(sum) {
  const text = `이동 ${num(sum.moves)} · 새 폴더 ${num(sum.new_folders)} · 변경 없음 ${num(sum.unchanged)}`;
  return sum.held > 0 ? `${text} · 직접 둔 항목 ${num(sum.held)}개는 그대로` : text;
}

// Is there anything for 적용 to do?
export function hasWork(after, edits = {}) {
  return summaryOf(after, edits).moves > 0 || Object.keys(edits.rename || {}).length > 0 || Object.keys(edits.merge || {}).length > 0;
}

// The body of POST /{tree}/structure/apply, exactly as the server reads it.
export function applyBody(id, after, edits = {}) {
  const nodes = flat(after);
  const known = new Map(nodes.map((node) => [node.key, node]));
  const body = { id, skip: [], skip_folders: [], rename: {}, merge: {}, include_hand: [] };
  const hand = new Set();
  for (const node of nodes) {
    const off = folderOff(node, edits);
    if (off) body.skip_folders.push(node.key);
    else {
      if (edits.rename?.[node.key] !== undefined) body.rename[node.key] = edits.rename[node.key];
      if (edits.merge?.[node.key] && destination(node.key, edits.merge, known) !== node.key) body.merge[node.key] = edits.merge[node.key];
    }
    for (const item of node.items || []) {
      if (!item.move) continue;
      const ticked = itemTicked(item, edits);
      if (item.hand) {
        if (ticked && !hand.has(item.id)) { hand.add(item.id); body.include_hand.push(item.id); }
      } else if (!ticked && item.op) body.skip.push(item.op);
    }
  }
  return body;
}

// --- the dialog ---------------------------------------------------------------------------------------------------------

const level = (n) => Math.min(Math.max(n, 1), LEVELS_MAX);

// Keys of a tree of rows: ArrowUp/Down move, ArrowLeft/Right fold, Space ticks, Enter opens the menu, F2 renames.
function treeKeys(box, event, hooks) {
  if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
  const target = event.target;
  if (target.matches?.('input[type="text"]')) return;
  const row = target.closest?.('[role="treeitem"]');
  if (!row || !box.contains(row)) return;
  const rows = [...box.querySelectorAll('[role="treeitem"]')];
  const at = rows.indexOf(row);
  const levelOf = (el) => Number(el.getAttribute("aria-level")) || 1;
  const go = (el) => { if (el) { event.preventDefault(); el.focus(); } };
  const onButton = target.matches?.("button");
  const onTick = target.matches?.('input[type="checkbox"]');
  const state = row.getAttribute("aria-expanded");
  switch (event.key) {
    case "ArrowDown": go(rows[at + 1]); break;
    case "ArrowUp": go(rows[at - 1]); break;
    case "Home": go(rows[0]); break;
    case "End": go(rows[rows.length - 1]); break;
    case "ArrowRight":
      if (state === "false") { event.preventDefault(); hooks.toggle(row, true); }
      else if (state === "true") go(rows[at + 1] && levelOf(rows[at + 1]) > levelOf(row) ? rows[at + 1] : null);
      break;
    case "ArrowLeft":
      if (state === "true") { event.preventDefault(); hooks.toggle(row, false); }
      else go([...rows.slice(0, at)].reverse().find((el) => levelOf(el) < levelOf(row)));
      break;
    case " ": {
      if (onButton || onTick) break;
      const tick = row.querySelector('input[type="checkbox"]:not(:disabled)');
      event.preventDefault();
      tick?.click();
      break;
    }
    case "Enter":
      if (onButton) break;
      event.preventDefault();  // the dialog's form must never submit from here
      hooks.menu?.(row);
      break;
    case "ContextMenu":
      event.preventDefault();
      hooks.menu?.(row);
      break;
    case "F2":
      if (!onButton) { event.preventDefault(); hooks.rename?.(row); }
      break;
    default:
  }
}

// call(suffix, method, body) -> answer (the helper of autoorg.js); applied(done) shows the toast with 되돌리기.
export function openStructure(tree, { call, applied, names = NAMES } = {}) {
  const st = {
    proposal: null, edits: newEdits(), split: [], modelOk: false, first: true, turn: 0, loading: false, gone: false,
    error: null, stale: "", closed: new Set(), open: new Set(), shown: {}, renaming: null, renameText: "", renameError: "",
    merging: null, mergeTo: "", focus: "", timer: null,
  };

  // controls are built once: a repaint never takes a slider from under the pointer
  const depth = h("input", { type: "range", id: "ot-depth", min: "1", max: "3", step: "1", value: "3", oninput: () => moved() });
  const grain = h("input", { type: "range", id: "ot-grain", min: "0", max: "4", step: "1", value: "2", oninput: () => moved() });
  const depthOut = h("output", { for: "ot-depth", class: "ot-out" }, "3단계");
  const grainOut = h("output", { for: "ot-grain", class: "ot-out" }, "2");
  const sumLine = h("p", { class: "ot-sum", role: "status", "aria-live": "polite" });
  const busyLine = h("p", { class: "ot-wait help", role: "status", hidden: true }, h("span", { class: "spin", "aria-hidden": "true" }), " 폴더 구조를 다시 만드는 중입니다…");
  const modelLine = h("p", { class: "help ot-model" });
  const slot = h("div", { class: "stack ot-notes" });
  const afterBox = h("div", { class: "ot-tree", role: "tree", "aria-label": "정리 후 폴더 구조" });
  const beforeBox = h("div", { class: "ot-tree", role: "tree", "aria-label": "지금 폴더 구조" });
  const afterScroll = h("div", { class: "ot-scroll", tabindex: "-1" }, afterBox);
  const foldAll = btn("전부 접기", () => toggleAll(), { kind: "quiet small", attrs: { "data-key": "ot-foldall" } });
  const refine = btn("AI로 이름 다듬기", () => propose({ model: true }), { kind: "small", glyph: "spark", attrs: { "data-key": "ot-refine" } });
  const applyBtn = h("button", { type: "button", class: "btn primary", "data-key": "ot-apply", onclick: () => apply() }, "적용");
  const body = h("div", { class: "stack ot ot-busy" },
    h("div", { class: "ot-bar" },
      sumLine,
      h("div", { class: "ot-sliders" },
        h("div", { class: "ot-slider" }, h("label", { for: "ot-depth" }, "단계"), depth, depthOut),
        h("div", { class: "ot-slider" }, h("label", { for: "ot-grain" }, "크기"), grain, grainOut,
          h("span", { class: "ot-ends help", "aria-hidden": "true" }, h("span", null, "더 크게"), h("span", null, "더 잘게")))),
      h("div", { class: "ot-modelrow" }, refine, modelLine), busyLine),
    slot,
    h("div", { class: "ot-cols" },
      h("section", { class: "ot-col", "aria-label": "지금" },
        h("div", { class: "ot-colhead" }, h("h3", null, "지금")),
        h("div", { class: "ot-scroll" }, beforeBox)),
      h("section", { class: "ot-col ot-after", "aria-label": "정리 후" },
        h("div", { class: "ot-colhead" }, h("h3", null, "정리 후"), foldAll),
        afterScroll,
        h("p", { class: "help ot-keys" }, "방향키로 이동 · 스페이스로 선택 · F2로 이름 바꾸기 · Enter로 메뉴"))));
  const cancel = btn("취소", () => dialog.close());
  const dialog = openDialog({
    title: `${names[tree] || tree} 폴더 구조 다시 짜기`, body, wide: true, cls: "ot-dialog",
    footer: [cancel, applyBtn], onSubmit: () => {},
    onClose: () => { st.gone = true; st.turn += 1; clearTimeout(st.timer); },
  });

  const after = () => st.proposal?.after || [];
  const view = () => visibleTree(after(), st.edits, { keepSkipped: true });

  function moved() {
    depthOut.textContent = `${depth.value}단계`;
    grainOut.textContent = grain.value;
    grain.setAttribute("aria-valuetext", ["아주 크게", "크게", "보통", "잘게", "아주 잘게"][Number(grain.value)] || "");
    clearTimeout(st.timer);
    st.split = [];
    st.timer = setTimeout(() => propose({ model: false }), DEBOUNCE_MS);
  }

  async function propose({ model = false, split } = {}) {
    clearTimeout(st.timer);
    if (split) st.split = split;
    const turn = ++st.turn;
    st.loading = true;
    st.error = null;
    st.stale = "";
    paintState();
    try {
      const data = await call(`/${tree}/structure`, "POST", {
        depth: Number(depth.value), granularity: Number(grain.value), split: st.split, model });
      if (turn !== st.turn || st.gone) return;  // an older answer never replaces a newer one
      accept(data);
    } catch (error) {
      if (turn !== st.turn || st.gone) return;
      st.loading = false;
      st.error = error;
      paintState();
    }
  }

  function accept(data) {
    st.proposal = data;
    st.loading = false;
    st.edits = newEdits();
    st.renaming = st.merging = null;
    st.shown = {};
    st.closed = new Set();
    st.open = new Set();
    if (st.first) {
      st.first = false;
      st.modelOk = data.model !== null && data.model !== undefined;
      if (Number.isInteger(data.depth)) depth.value = String(data.depth);
      if (Number.isInteger(data.granularity)) grain.value = String(data.granularity);
      depthOut.textContent = `${depth.value}단계`;
      grainOut.textContent = grain.value;
    }
    paintState();
  }

  // --- painting ---

  function paintState() {
    body.classList.toggle("ot-busy", st.loading);
    body.setAttribute("aria-busy", String(st.loading));
    busyLine.hidden = !st.loading;
    const p = st.proposal;
    refine.hidden = !st.modelOk;
    refine.disabled = st.loading;
    modelLine.textContent = !p ? "" : p.model ? `이름은 ${p.model}로 다듬었습니다.` : "AI 연결 없이 규칙으로 만든 이름입니다.";
    const notes = [];
    if (st.error) {
      notes.push(callout("crit", h("p", { class: "message" }, st.error.message || String(st.error)), {
        head: p ? "다시 만들지 못했습니다" : "폴더 구조를 만들지 못했습니다",
        action: btn("다시 시도", () => propose({ model: false }), { kind: "small" }) }));
    }
    if (st.stale) {
      notes.push(callout("warn", h("p", null, st.stale), { head: "그사이 항목이 바뀌었습니다",
        action: btn("다시 만들기", () => propose({ model: false }), { kind: "small", attrs: { "data-key": "ot-redo" } }) }));
    }
    if (p?.guard?.text) notes.push(callout("warn", h("p", null, p.guard.text)));
    if (p?.notes?.length) notes.push(callout("info", h("ul", { class: "ao-notes" }, p.notes.map((text) => h("li", null, text)))));
    fill(slot, notes);
    paintAfter();
    paintBefore();
    paintSum();
  }

  function paintSum() {
    const p = st.proposal;
    const sum = p ? summaryOf(p.after, st.edits) : null;
    sumLine.textContent = !p ? "폴더 구조를 만드는 중입니다…" : summaryText(sum);
    applyBtn.disabled = !p || st.loading || !!st.stale || !hasWork(p.after, st.edits);
  }

  const toggleKey = (key, open) => {
    if (open) st.closed.delete(key); else st.closed.add(key);
    paintAfter();
  };

  function allFolders(list = view(), out = []) {
    for (const node of list) { if (node.children.length || node.items.length) out.push(node.key); allFolders(node.children, out); }
    return out;
  }

  function toggleAll() {
    const keys = allFolders();
    const anyOpen = keys.some((key) => !st.closed.has(key));
    st.closed = new Set(anyOpen ? keys : []);
    st.open = new Set(anyOpen ? [] : allFolders(st.proposal?.before || []));
    paintAfter();
    paintBefore();
  }

  function paintBefore() {
    const rows = [];
    const walk = (list, depthNo) => {
      for (const node of list) {
        const kids = (node.children || []).length > 0;
        const open = st.open.has(node.key);
        rows.push(h("div", { class: `ot-row ot-folder ot-d${level(depthNo)}`, role: "treeitem", "aria-level": String(depthNo),
          "aria-expanded": kids ? String(open) : null, tabindex: rows.length ? "-1" : "0", "data-node": node.key, "data-key": `ot-b-${node.key}`,
          onclick: (e) => { if (kids && !e.target.closest("button")) { st.open[open ? "delete" : "add"](node.key); paintBefore(); } } },
        chevron(kids, open, () => { st.open[open ? "delete" : "add"](node.key); paintBefore(); }),
        icon(node.key === INBOX ? "inbox" : "folder", "ot-ico"),
        h("span", { class: "ot-name" }, node.name),
        h("span", { class: "ot-count" }, `${num(node.total)}개`)));
        if (kids && open) walk(node.children, depthNo + 1);
      }
    };
    walk(st.proposal?.before || [], 1);
    fill(beforeBox, rows.length ? rows : h("p", { class: "help ot-none" }, "아직 폴더가 없습니다."));
  }

  const chevron = (expandable, open, onclick) => expandable
    ? h("button", { type: "button", class: `btn quiet iconbtn small ot-chev${open ? " open" : ""}`, tabindex: "-1",
      "aria-label": open ? "접기" : "펼치기", onclick }, icon("chev"))
    : h("span", { class: "ot-gap", "aria-hidden": "true" });

  function parentOf(list, key, parent = null) {
    for (const node of list) {
      if (node.key === key) return { parent, siblings: list };
      const found = parentOf(node.children, key, node);
      if (found) return found;
    }
    return null;
  }

  function startRename(node) {
    if (node.key === INBOX) return;
    st.renaming = node.key;
    st.renameText = node.name;
    st.renameError = "";
    st.merging = null;
    paintAfter();
    const input = afterBox.querySelector('[data-key="ot-rn"]');
    input?.focus();
    input?.select();
  }

  function commitRename(node) {
    const verdict = checkName(st.renameText);
    if (!verdict.ok) {
      st.renameError = verdict.error;
      paintAfter();
      afterBox.querySelector('[data-key="ot-rn"]')?.focus();
      return;
    }
    if (verdict.name === node.srcName) delete st.edits.rename[node.key]; else st.edits.rename[node.key] = verdict.name;
    st.renaming = null;
    paintAfter();
    paintSum();
    afterBox.querySelector(`[data-key="${CSS.escape(`ot-f-${node.key}`)}"]`)?.focus();
  }

  function cancelRename(node) {
    st.renaming = null;
    paintAfter();
    afterBox.querySelector(`[data-key="${CSS.escape(`ot-f-${node.key}`)}"]`)?.focus();
  }

  function rowMenu(node, anchor) {
    openMenu(anchor, [
      { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => startRename(node) },
      { label: "합치기…", icon: "move", onSelect: () => { st.merging = node.key; st.mergeTo = ""; st.renaming = null; paintAfter(); } },
      { label: "더 잘게 나누기", icon: "folder-plus", disabled: node.level >= 3 || node.total < 2,
        tip: node.level >= 3 ? "3단계보다 깊게는 나누지 않습니다" : null,
        onSelect: () => propose({ model: false, split: [...new Set([...st.split, node.srcPath])] }) },
      node.merged.length > 0 && { label: "합치기 풀기", icon: "undo", onSelect: () => {
        for (const [from, to] of Object.entries(st.edits.merge)) if (to === node.key) delete st.edits.merge[from];
        paintAfter(); paintSum();
      } },
      node.new && { label: node.skipped ? "이 폴더 만들기" : "이 폴더 만들지 않기", icon: node.skipped ? "folder-plus" : "x",
        onSelect: () => { if (node.skipped) delete st.edits.off[node.key]; else st.edits.off[node.key] = true; paintAfter(); paintSum(); } },
    ]);
  }

  const nodeOf = (row) => {
    const key = row.getAttribute("data-node");
    const find = (list) => { for (const n of list) { if (n.key === key) return n; const f = find(n.children); if (f) return f; } return null; };
    return find(view());
  };

  function folderRow(node, depthNo, expandable, open, rows) {
    const inbox = node.key === INBOX;
    const key = `ot-f-${node.key}`;
    const tick = node.new && !inbox
      ? h("input", { type: "checkbox", checked: !node.skipped, "aria-label": `${node.name} 폴더 만들기`, "data-key": `${key}-c`,
        onchange: (e) => { if (e.target.checked) delete st.edits.off[node.key]; else st.edits.off[node.key] = true; paintAfter(); paintSum(); } })
      : h("span", { class: "ot-gap", "aria-hidden": "true" });
    const naming = st.renaming === node.key
      ? h("span", { class: "ot-rename" },
        h("input", { type: "text", class: "input", value: st.renameText, maxlength: "60", "aria-label": `${node.name} 새 이름`, "data-key": "ot-rn",
          "aria-invalid": st.renameError ? "true" : null,
          oninput: (e) => { st.renameText = e.target.value; },
          onkeydown: (e) => {
            if (e.isComposing) return;
            if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); commitRename(node); }
            else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancelRename(node); }
          } }),
        st.renameError && h("span", { class: "error", role: "alert" }, st.renameError))
      : h("span", { class: "ot-name" }, node.name);
    const more = inbox ? null : h("button", { type: "button", class: "btn quiet iconbtn small ot-more", tabindex: "-1", "aria-haspopup": "menu",
      "aria-label": `${node.name} 메뉴`, "data-key": `${key}-m`, onclick: (e) => rowMenu(node, e.currentTarget) }, icon("more"));
    const row = h("div", { class: `ot-row ot-folder ot-d${level(depthNo)}${node.skipped ? " ot-off" : ""}`, role: "treeitem",
      "aria-level": String(depthNo), "aria-expanded": expandable ? String(open) : null, tabindex: st.focus === key ? "0" : "-1",
      "data-node": node.key, "data-key": key,
      onclick: (e) => { if (expandable && !e.target.closest("button, input")) toggleKey(node.key, !open); } },
    tick, chevron(expandable, open, () => toggleKey(node.key, !open)),
    icon(node.new ? "folder-plus" : inbox ? "inbox" : "folder", "ot-ico"), naming,
    node.new && h("span", { class: "chip accent" }, "새 폴더"),
    h("span", { class: "ot-count" }, `${num(node.total)}개`), more,
    (node.reason || node.merged.length > 0) && h("span", { class: "ot-reason help" },
      node.reason, node.reason && node.merged.length > 0 && " · ", node.merged.length > 0 && `합친 폴더: ${node.merged.join(", ")}`));
    rows.push(row);
    if (st.merging === node.key) rows.push(mergePanel(node, depthNo));
  }

  function mergePanel(node, depthNo) {
    const found = parentOf(view(), node.key);
    const options = [];
    for (const sib of found?.siblings || []) if (sib.key !== node.key && sib.key !== INBOX) options.push([sib.key, sib.name]);
    if (found?.parent) options.push([found.parent.key, `위 폴더: ${found.parent.name}`]);
    const radios = options.map(([value, label]) => h("label", { class: "check ao-opt" },
      h("input", { type: "radio", name: "ot-merge", value, checked: st.mergeTo === value, onchange: () => { st.mergeTo = value; go.disabled = false; } }), h("span", null, label)));
    const go = btn("합치기", () => {
      if (!st.mergeTo) return;
      st.edits.merge[node.key] = st.mergeTo;
      st.merging = null;
      paintAfter(); paintSum();
    }, { kind: "small primary", attrs: { disabled: st.mergeTo ? null : true } });
    return h("div", { class: `ot-merge ot-d${level(depthNo)}`, role: "group", "aria-label": `${node.name} 합치기` },
      h("p", { class: "help" }, `‘${node.name}’ 폴더의 항목과 하위 폴더를 아래 폴더로 옮겨 합칩니다.`),
      options.length ? h("div", { class: "ot-picks" }, radios) : h("p", { class: "help" }, "합칠 수 있는 다른 폴더가 없습니다."),
      h("div", { class: "ot-mergebar" }, go, btn("취소", () => { st.merging = null; paintAfter(); }, { kind: "quiet small" })));
  }

  function itemRow(item, node, depthNo) {
    const key = `ot-i-${item.id}`;
    const ticked = itemTicked(item, st.edits);
    const tick = item.move
      ? h("input", { type: "checkbox", checked: ticked, disabled: node.skipped || null, "aria-label": `${item.title || "제목 없음"} 옮기기`, "data-key": `${key}-c`,
        onchange: (e) => { st.edits.ticks[item.id] = e.target.checked; paintSum(); } })
      : h("span", { class: "ot-gap", "aria-hidden": "true" });
    const where = item.move ? `${item.from || "미분류"} → ${node.path}` : item.from || "";
    return h("div", { class: `ot-row ot-item ot-d${level(depthNo)}${node.skipped ? " ot-off" : ""}`, role: "treeitem", "aria-level": String(depthNo),
      tabindex: st.focus === key ? "0" : "-1", "data-node": node.key, "data-key": key },
    tick, h("span", { class: "ot-title" }, item.title || "제목 없음"),
    item.hand && h("span", { class: "chip" }, "직접 둔 항목"),
    !item.move && !item.hand && h("span", { class: "chip" }, "그대로"),
    (where || item.reason) && h("span", { class: "ot-reason help" }, where, where && item.reason && " · ", item.reason));
  }

  function paintAfter() {
    const rows = [];
    const walk = (list, depthNo) => {
      for (const node of list) {
        const expandable = node.children.length > 0 || node.items.length > 0 || node.more > 0;
        const open = !st.closed.has(node.key);
        folderRow(node, depthNo, expandable, open, rows);
        if (!expandable || !open) continue;
        walk(node.children, depthNo + 1);
        const shown = st.shown[node.key] || ITEMS_FIRST;
        for (const item of node.items.slice(0, shown)) rows.push(itemRow(item, node, depthNo + 1));
        const rest = node.items.length - shown;
        if (rest > 0) {
          rows.push(h("div", { class: `ot-row ot-rest ot-d${level(depthNo + 1)}` },
            btn(`${num(rest)}개 더 보기`, () => { st.shown[node.key] = shown + ITEMS_FIRST; paintAfter(); }, { kind: "quiet small", attrs: { "data-key": `ot-more-${node.key}` } })));
        } else if (node.more > 0) {
          rows.push(h("p", { class: `ot-row ot-rest help ot-d${level(depthNo + 1)}` }, `외 ${num(node.more)}개`));
        }
      }
    };
    walk(st.proposal ? view() : [], 1);
    const first = rows.find((row) => row.getAttribute?.("role") === "treeitem");
    if (first && !rows.some((row) => row.getAttribute?.("tabindex") === "0")) first.setAttribute("tabindex", "0");
    const top = afterScroll.scrollTop;
    fill(afterBox, rows.length ? rows : h("p", { class: "help ot-none" }, st.loading ? "" : "정리할 항목이 없습니다."));
    afterScroll.scrollTop = top;
    const keys = allFolders();
    foldAll.textContent = keys.some((key) => !st.closed.has(key)) ? "전부 접기" : "전부 펼치기";
  }

  // --- events on the two trees ---

  const roving = (box) => box.addEventListener("focusin", (e) => {
    const row = e.target.closest?.('[role="treeitem"]');
    if (!row) return;
    for (const other of box.querySelectorAll('[role="treeitem"][tabindex="0"]')) if (other !== row) other.setAttribute("tabindex", "-1");
    row.setAttribute("tabindex", "0");
    if (box === afterBox) st.focus = row.getAttribute("data-key") || "";
  });
  roving(afterBox);
  roving(beforeBox);
  afterBox.addEventListener("keydown", (e) => treeKeys(afterBox, e, {
    toggle: (row, open) => toggleKey(row.getAttribute("data-node"), open),
    menu: (row) => {
      const node = nodeOf(row);
      const anchor = row.querySelector(".ot-more");
      if (node && anchor && row.classList.contains("ot-folder")) rowMenu(node, anchor);
    },
    rename: (row) => { const node = row.classList.contains("ot-folder") ? nodeOf(row) : null; if (node) startRename(node); },
  }));
  beforeBox.addEventListener("keydown", (e) => treeKeys(beforeBox, e, {
    toggle: (row, open) => { st.open[open ? "add" : "delete"](row.getAttribute("data-node")); paintBefore(); },
  }));

  // --- apply ---

  async function apply() {
    const p = st.proposal;
    if (!p || st.loading) return;
    dialog.setError(null);
    try {
      const done = await busy(applyBtn, () => call(`/${tree}/structure/apply`, "POST", applyBody(p.id, p.after, st.edits)));
      if (st.gone) return;
      dialog.close();
      applied?.(done);
    } catch (error) {
      if (error?.code === "stale") { st.stale = error.message || "그사이 항목이 바뀌었습니다. 다시 만들어 주세요."; paintState(); }
      else dialog.setError(error);
    } finally {
      if (!st.gone) paintSum();
    }
  }

  paintState();
  propose({ model: true });
  return dialog;
}
