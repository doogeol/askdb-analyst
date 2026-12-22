// The wiki tree (design wiki editor 4.2, 4.6, 6.1) with its dialogs: new note, new folder, rename, move,
// delete, trash. It draws what GET /wiki says and asks the server for every change; the paths it sends are
// the ones the listing gave, never built by hand. Names and titles are data: text nodes only.
// wiki.js hands in what it owns (`host`): the app, the data, a reload, the open page, and three callbacks.
import { activity } from "./statsnav.js";
import { h, icon, fill, btn, busy, openDialog, confirmDialog, openMenu, toast, num, when } from "./ui.js";
import { docNotice } from "./wikiview.js";
import { templateField, manageTemplates } from "./wikitemplates.js";
import { isDue } from "./wikidue.js";
import { openOrganize, registerOrganize } from "./explorerai.js";
import { hold, release } from "./aijobs.js";
import { attach as attachFold } from "./treefold.js";
import * as ao from "./autoorg.js";
import * as bz from "./busy.js";
import * as busymodel from "./busymodel.js";
import { isPage, stemOf, typeOf } from "./wikipath.js";
import { noteText } from "./mdxview.js";
import { createSelection, macToggle, topmost } from "./selection.js";
import { withoutPaths } from "./treestore.js";

// A fine pointer (mouse, pen) can drag; a touch screen scrolls and long-presses. Read when needed, never at load.
const FINE = { get matches() { return window.matchMedia("(pointer: fine)").matches; } };

export const SYSTEM = { terms: "용어", rules: "규칙", topics: "주제", sources: "자료 개요" };
const TYPE = "application/x-askdb-wiki";
const LEVELS = 3;        // folder levels of people's folders (design 2.2)
const BUILT_STAYS = "AI가 만든 문서는 제자리에 둡니다. 복사본을 만들어 옮기세요.";
const SYSTEM_FOLDER = "이 폴더는 askdb가 관리합니다.";
const TOO_DEEP = "폴더는 세 단계까지 만들 수 있습니다.";
const EMPTY_NAME = "이름에 쓸 수 없는 글자가 있거나 비어 있습니다.";
const HTML_NOTE = "HTML 문서가 들어 있는 노트";
const MAX_HTML_FILES = 10;
const BOUND_MS = 60000;  // GET {base}/peer/bound is asked no more often than this
const BOUND_WORDS = { 1: "보기", 2: "구독", 3: "제안", 4: "편집" };

// 을 after a final consonant, 를 after a vowel; both when the last letter does not say.
export function objectParticle(word) {
  const code = String(word).charCodeAt(String(word).length - 1) - 0xAC00;
  if (code < 0 || code > 11171) return "을(를)";
  return code % 28 ? "을" : "를";
}

// 로 after a vowel or ㄹ, 으로 after another consonant.
function toParticle(word) {
  const code = String(word).charCodeAt(String(word).length - 1) - 0xAC00;
  if (code < 0 || code > 11171) return "(으)로";
  return code % 28 && code % 28 !== 8 ? "으로" : "로";
}

// The state of a page in one chip: a glyph and a word (design 6.1); colour only reinforces.
export function chipOf(p) {
  const word = stateWord(p);
  if (!word) return null;
  if (word === "원본 바뀜") return h("span", { class: "chip warn" }, icon("warn"), word);
  if (word === "확정") return h("span", { class: "chip good" }, icon("tick"), word);
  if (word === "AI 초안") return h("span", { class: "chip info" }, icon("info"), word);
  return h("span", { class: "chip" }, word);
}

// The word of that chip, for every place that says the state of a page (the chip, 속성 › 상태).
export function stateWord(p) {
  if (p.kind === "index") return null;
  if (p.status === "rejected") return "사용 안 함";
  if (p.stale) return "원본 바뀜";
  if (p.status === "reviewed") return "확정";
  if (p.kind === "note") return "작성 중";
  if (p.origin === "human") return "직접 쓴 문서";
  return "AI 초안";
}

const dirOf = (path) => (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "");
const baseOf = (path) => path.slice(path.lastIndexOf("/") + 1);
const within = (path, folder) => path === folder || path.startsWith(`${folder}/`);
const segments = (path) => (path ? path.split("/") : []);
const escaped = (value) => CSS.escape(value);
const ko = (a, b) => String(a).localeCompare(String(b), "ko");

// A folder name as people read it: `_` stands for a space in the file system.
export const folderName = (path) => (SYSTEM[path] || baseOf(path).replaceAll("_", " "));
export const folderLabel = (path) => segments(path).map((part, i) => (i === 0 && SYSTEM[part] ? SYSTEM[part]
  : part.replaceAll("_", " "))).join(" / ");
const urlOf = (path) => path.split("/").map(encodeURIComponent).join("/");

function sizeText(bytes) {
  const n = Number(bytes) || 0;
  return n < 1024 ? `${num(n)} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
}

// A dialog closes with a task of its own, after which the page gives the keyboard back to its opener:
// whoever wants the keyboard elsewhere must wait for that.
function shutting() {
  let done;
  const closed = new Promise((resolve) => { done = resolve; });
  return {
    onClose: () => done(),
    close: async (dialog) => {
      dialog.close();
      await Promise.race([closed, new Promise((resolve) => setTimeout(resolve, 300))]);
    },
  };
}

const field = (label, input, id) => h("div", { class: "field" }, h("label", { for: id }, label), input);

export function createTree(host) {
  const app = host.app;
  const pager = h("nav", { class: "wk-turn", hidden: true, "aria-label": "문서 목록 페이지" });
  let start = 0, group = "", seek = "";
  function windowOf(items, key) {
    if (key !== group) { group = key; start = 0; }
    const size = host.data().limits?.pages || 2000;
    const count = items.length;
    if (seek && key === "tree") {
      const at = items.findIndex((r) => r.id === seek);
      if (at !== -1) start = Math.floor(at / size) * size;
      seek = "";
    }
    const last = Math.max(0, Math.ceil(count / size) - 1);
    start = Math.min(start, last * size);
    pager.hidden = !last;
    if (!last) return items;
    const step = (by) => {
      start += by * size;
      if (key === "tree") { rowFocus = ""; wanted = null; paint(); }
      else host.repaintList();
      pager.closest(".wk-side")?.querySelector(".wk-list")?.scrollTo(0, 0);
      pager.querySelector("button:not(:disabled)")?.focus({ preventScroll: true });
    };
    const turn = (label, by, disabled) => btn(label, () => step(by), { kind: "small quiet",
      attrs: { "data-key": by < 0 ? "wk-prev" : "wk-next", disabled: disabled || null } });
    fill(pager, turn("이전", -1, start === 0),
      h("span", { role: "status", title: `전체 ${num(count)}개` }, `${num(start / size + 1)} / ${num(last + 1)}`),
      turn("다음", 1, start === last * size));
    return items.slice(start, start + size);
  }

  const el = h("div", { class: "wk-tree", role: "tree", "aria-multiselectable": "true", "aria-label": "문서 트리" });
  let loadedFor = null;           // the project whose 정렬 was read
  let rowOf = new Map();          // row element -> its row
  let selected = null;            // a folder chosen in the tree or the breadcrumb
  let rowFocus = "";              // the roving tab stop
  let wanted = null;              // {id, at}: where the keyboard goes once the row is drawn
  let drag = null, refused = "", dragMany = [];
  let later = false;
  let typed = "", typedAt = 0, swallow = false, press = null;

  // A dialog, a queued write and all its undo steps belong to the project where they started.
  function treeAction() {
    const { id, turn } = app.state, base = app.base(id);
    const check = () => {
      if (id !== app.state.id || turn !== app.state.turn) throw new Error("프로젝트가 바뀌어 작업을 중단했습니다.");
    };
    const api = async (path, method = "GET", body) => {
      check();
      const result = await app.api(`${base}/wiki${path}`, method, body);
      check();
      return result;
    };
    return { turn, api };
  }
  const say = (error) => toast(error?.message || String(error), { ms: 6000 });
  // A toast with `되돌리기`; while it is shown, Ctrl+Z in the tree does the same.
  let undoing = null;   // {node, run}
  function undoToast(turn, message, run) {
    if (turn !== app.state.turn) return;
    const project = app.state.id;
    const mine = { node: null, run: () => {
      if (mine === undoing) undoing = null;
      if (turn === app.state.turn && project === app.state.id) run();
    } };
    toast(message, { ms: 8000, action: { label: "되돌리기", onclick: mine.run } });
    mine.node = document.getElementById("toasts")?.lastElementChild || null;
    mine.node?.classList.add("wk-undo");
    undoing = mine;
  }
  function onUndoKey(e) {
    if (e.code !== "KeyZ" || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.isComposing) return;
    if (e.target.closest?.("input, textarea, select") || !undoing?.node?.isConnected) return;
    e.preventDefault();
    const { node, run } = undoing;
    node.remove();
    run();
  }
  // What is closed is kept by treefold.js (per project); here only the sort is read for a project.
  const openSet = () => {
    if (loadedFor !== app.state.id) {
      loadedFor = app.state.id;
      sortMode = app.pref("wikiSort") === "recent" ? "recent" : "name";
    }
  };

  // Fold and unfold (treefold.js): a folder's id is its path, a note's is `p:` and its path.
  const idOf = (node) => { const r = rowOf.get(node); return !r ? "" : r.type === "folder" ? r.path : r.type === "trash" ? "trash" : `${r.pinned ? "pin" : "p"}:${r.p.path}`; };
  const fold = attachFold(el, {
    key: "wiki", project: () => app.state.id, prefs: { get: app.pref, set: app.setPref },
    nodes: () => {
      const data = host.data();
      if (!data) return null;
      const known = new Set((data.folders || []).map((f) => f.path));
      for (const p of data.pages) if (p.folder) known.add(p.folder);
      for (const path of [...known]) for (let at = dirOf(path); at; at = dirOf(at)) known.add(at);
      return [...[...known].map((path) => ({ id: path, parent: dirOf(path) || null, folder: true })),
        ...data.pages.map((p) => ({ id: `p:${p.path}`, parent: p.folder || null, folder: false }))];
    },
    rowSelector: ".wk-trow", getId: idOf, getLevel: (node) => Number(node.getAttribute("aria-level")),
    isFolder: (node) => rowOf.get(node)?.type === "folder", chevron: ".wk-tchev", label: ".wk-tname",
    active: () => (selected !== null ? selected : host.current() ? `p:${host.current()}` : null),
    attention: () => (!fold.hasFolders() ? [] : host.data()?.pages || []).filter((p) => host.stuckAt?.(p.path) || ["ready", "running"].includes(host.aiAt?.(p.path))).map((p) => `p:${p.path}`),
    legacyOpen: () => app.pref("wikiOpen"), rowToggles: () => true, onChange: (change) => patch(change),
  });

  // --- what the listing says ------------------------------------------------------------------

  function model() {
    const data = host.data();
    const system = new Set();
    const known = new Set();
    for (const f of data.folders || []) {
      known.add(f.path);
      if (f.system) system.add(f.path);
    }
    for (const p of data.pages) if (p.folder && !known.has(p.folder)) known.add(p.folder);  // never hide a page
    const kids = new Map(), pages = new Map(), count = new Map(), byPath = new Map();
    const people = [...known].filter((path) => !system.has(path));
    for (const path of people) {
      const parent = dirOf(path);
      if (parent && !known.has(parent)) known.add(parent);
    }
    for (const path of [...known].filter((x) => !system.has(x))) {
      const parent = dirOf(path);
      kids.set(parent, [...(kids.get(parent) || []), path]);
    }
    for (const list of kids.values()) list.sort((a, b) => ko(folderName(a), folderName(b)));
    for (const p of data.pages) {
      byPath.set(p.path, p);
      if (!p.folder) continue;
      if (!pages.has(p.folder)) pages.set(p.folder, []);
      pages.get(p.folder).push(p);
      for (let at = p.folder; at; at = dirOf(at)) count.set(at, (count.get(at) || 0) + 1);
    }
    for (const list of pages.values()) list.sort((a, b) => (sortMode === "recent" && b.changed !== a.changed ? b.changed - a.changed : ko(a.title, b.title)));
    const tops = [...system].sort((a, b) => Object.keys(SYSTEM).indexOf(a) - Object.keys(SYSTEM).indexOf(b));
    return { system, kids, pages, count, byPath, known, tops: [...tops, ...(kids.get("") || [])] };
  }

  const levelsBelow = (path, m) => Math.max(1, ...[...m.known].filter((f) => within(f, path))
    .map((f) => segments(f).length - segments(path).length + 1));

  // Every folder a person may choose, system ones first: [{path, depth}].
  function folderList(m, { people = false } = {}) {
    const out = [];
    const walk = (path, depth) => {
      out.push({ path, depth });
      for (const kid of m.kids.get(path) || []) walk(kid, depth + 1);
    };
    for (const top of m.tops) if (!(people && m.system.has(top))) walk(top, 0);
    return out;
  }

  // What a move of `item` into `to` ("" is the top) would be: {ok} or {ok: false, say} (say: what to tell).
  function verdict(item, to, m) {
    if (dirOf(item.path) === to) return { ok: false, say: null };
    if (item.type === "page") {
      if (item.built) return { ok: false, say: BUILT_STAYS };
      return to ? { ok: true } : { ok: false, say: null };
    }
    if (within(to, item.path)) return { ok: false, say: null };
    if (m.system.has(segments(to)[0] || "")) return { ok: false, say: SYSTEM_FOLDER };
    if ((to ? segments(to).length : 0) + levelsBelow(item.path, m) > LEVELS) return { ok: false, say: TOO_DEEP };
    return { ok: true };
  }

  const itemOf = (row, m = model()) => (row.type === "page"
    ? { type: "page", path: row.p.path, title: row.p.title, built: !!row.p.built, p: row.p }
    : { type: "folder", path: row.path, title: folderName(row.path), count: m.count.get(row.path) || 0,
      system: m.system.has(row.path) });

  // --- 구독 (design-agent §2.4) ----------------------------------------------------------------

  // What other PCs share, read-only and titles only, under the tree; hidden while there is nothing.
  const bound = h("section", { class: "ag-bound", "aria-label": "구독", hidden: true });
  let boundFor = "", boundAt = 0;
  function paintBound() {
    const id = app.state.id;
    if (id !== boundFor) { boundFor = id; boundAt = 0; bound.hidden = true; fill(bound); }
    if (Date.now() - boundAt < BOUND_MS) return;
    boundAt = Date.now();
    app.api(`${app.base()}/peer/bound`).then(({ subs }) => {
      if (app.state.id !== id) return;
      bound.hidden = !subs.length;
      fill(bound, h("h3", { class: "wk-tcap" }, "구독"), subs.map((sub) => h("details", { open: true },
        h("summary", { "data-key": `wk-sub ${sub.id}` }, h("span", null, sub.name), " ", h("span", { class: "chip" }, BOUND_WORDS[sub.level])),
        h("ul", null, sub.items.map((item) => h("li", null, btn(item.title, () => import("./agentsubs.js").then((m) => m.openItem(sub, item)),
          { kind: "quiet small ag-start", attrs: { "data-key": `wk-bound ${sub.id} ${item.id}` } })))))));
    }, () => { bound.hidden = true; });  // no such route here, or a remote screen: no section
  }

  // --- drawing --------------------------------------------------------------------------------

  function rowsOf(m) {
    const data = host.data(), out = [];
    const index = data.pages.find((p) => p.kind === "index");
    if (index) out.push({ type: "page", id: `p:${index.path}`, p: index, level: 1 });
    const pinned = (data.pinned || []).map((path) => m.byPath.get(path)).filter(Boolean);
    pinned.forEach((p) => out.push({ type: "page", id: `pin:${p.path}`, p, level: 1, pinned: true }));
    const flat = [];
    const walk = (path, level) => {
      const isOpen = fold.isOpen(path);
      out.push({ type: "folder", id: `f:${path}`, path, level, system: m.system.has(path), open: isOpen,
        count: m.count.get(path) || 0 });
      if (!isOpen) return;
      for (const kid of m.kids.get(path) || []) walk(kid, level + 1);
      for (const p of m.pages.get(path) || []) {
        const row = { type: "page", id: `p:${p.path}`, p, level: level + 1 };
        flat.push(row);
        out.push(row);
      }
    };
    for (const top of m.tops) walk(top, 1);
    out.push({ type: "trash", id: "trash", level: 1, count: data.trash?.count || 0 });
    const shown = windowOf(flat, "tree");
    if (shown === flat) return out;
    const keep = new Set(shown);
    // Keep the parents of every visible note. Collapsed and empty folders remain reachable.
    const branches = new Set();
    for (const row of shown) {
      for (let folder = row.p.folder; folder; folder = dirOf(folder)) branches.add(folder);
    }
    for (const row of out) {
      if (row.type !== "folder" || (row.open && row.count)) continue;
      for (let folder = row.path; folder; folder = dirOf(folder)) branches.add(folder);
    }
    return out.filter((r) => r.type === "folder" ? branches.has(r.path)
      : !r.p || r.pinned || r.p.kind === "index" || keep.has(r));
  }

  function rowEl(row, current) {
    const folder = row.type === "folder", trash = row.type === "trash";
    const title = folder ? folderName(row.path) : trash ? "휴지통" : row.p.title;
    const chip = row.type === "page" ? chipOf(row.p) : null;
    const word = chip?.textContent || "";
    const isPicked = !trash && selectable(row) && sel.has(keyOf(row));
    const isSelected = sel.size ? isPicked : folder ? selected === row.path : trash ? false : selected === null && current === row.p.path;
    const stuck = row.type === "page" && !!host.stuckAt?.(row.p.path);
    const late = row.type === "page" && !row.p.snoozed && isDue(row.p);
    const ai = row.type === "page" ? host.aiAt?.(row.p.path) : "";
    const aiJobs = host.aiJobs?.() || [];  // every AI job of this project that has a note: running, saved or waiting for 검토하기
    // The mark of the AI jobs: on their note (state, time of its job), and on every folder above them as a count (busy.js).
    const aiMark = row.type === "page" ? busymodel.wikiMark(aiJobs.find((j) => j.path === row.p.path)?.state || ai,
      aiJobs.find((j) => j.path === row.p.path)?.since, Date.now())
      : folder ? busymodel.folderMark(busymodel.jobCounts(aiJobs.filter((j) => j.path.startsWith(`${row.path}/`)))) : null;
    const aiGlyph = aiMark && aiMark.state !== "idle" ? bz.glyph(aiMark) : null;
    if (aiGlyph) aiGlyph.title = aiMark.tip;
    const aiWord = ai === "ready" ? "AI 제안 도착" : ai === "running" ? "AI 작성 중" : ai === "failed" ? "AI 답을 받지 못함" : "";
    // The kind is said first (never only coloured); the name follows with the words that are seen (treekinds.css).
    const kind = trash ? "archived" : folder ? "folder" : row.pinned ? "pinned" : "note";
    const mdx = row.type === "page" && typeOf(row.p.path) === "mdx";
    const label = folder ? `폴더 ${title}, 문서 ${num(row.count)}개` + (aiGlyph ? `, ${aiMark.tip}` : "") : trash ? `휴지통 ${num(row.count)}개`
      : [row.pinned ? (mdx ? "고정됨 MDX 노트" : "고정됨 위키 노트") : mdx ? "MDX 노트" : row.p?.mindmap ? "마인드맵 노트" : "위키 노트", title, word, aiWord, late && "점검 필요", stuck && "저장하지 못한 글"].filter(Boolean).join(" ");
    const draggable = FINE.matches && !row.pinned
      && ((row.type === "page" && row.p.kind !== "index") || (folder && !row.system));
    const key = trash ? "wk-trash" : row.pinned ? `wk-pin ${row.p.path}` : folder ? `wk-f ${row.path}` : `wk-p ${row.p.path}`;
    const node = h("div", { class: `wk-trow${isPicked ? " is-picked" : ""}${clip.some((c) => c.path === (folder ? row.path : row.p?.path)) ? " is-cut" : ""}${folder ? " is-folder" : ""}${trash ? " is-trash" : ""}${row.system ? " is-system" : ""}`, role: "treeitem",
      "data-kind": kind, tabindex: "-1", "data-key": key, "data-row": row.id, "aria-level": String(row.level),
      "aria-expanded": folder ? String(row.open) : null, "aria-selected": String(isSelected),
      "aria-label": folder ? `폴더 ${title} ${num(row.count)}` : label,
      "aria-description": folder ? label : null,
      title: folder ? label : !trash && row.p.html ? `${title} · ${HTML_NOTE}` : title, draggable: draggable ? "true" : null },
    h("span", { class: "wk-tchev", "aria-hidden": "true" }, folder && icon("chev")),
    icon(trash ? "trash" : folder ? (row.system ? "book" : row.open ? "folder-open" : "folder") : row.pinned ? "pin" : row.p.mindmap ? "mindmap" : row.p.html ? "code" : "doc", "wk-tglyph kind-ico"),
    h("span", { class: "wk-tname" }, title),
    mdx && h("span", { class: "wk-mdxbadge", "aria-hidden": "true" }, "MDX"),
    stuck && h("span", { class: "wk-dot", "aria-hidden": "true" }),
    late && h("span", { class: "wk-duedot", "aria-hidden": "true" }),
    // the proposal's mark takes the status chip's place, so that the title is still read
    !folder && " ", ai === "ready" ? h("span", { class: "chip info wk-aichip", "aria-hidden": "true" }, aiWord) : chip,
    aiGlyph,
    (folder || (trash && row.count > 0)) && " ",
    (folder || (trash && row.count > 0)) && h("span", { class: "wk-tcount", "aria-hidden": "true" }, num(row.count)),
    !trash && h("button", { type: "button", class: "wk-more", tabindex: "-1", "aria-haspopup": "menu",
      "aria-label": `${title} 메뉴`, "data-key": `wk-more ${row.id}` }, icon("more")));
    node.style.setProperty("--wk-depth", String(row.level - 1));
    rowOf.set(node, row);
    return node;
  }

  // `springing`: a folder opens under a dragged row; the dragged row's element stays where it is (a moved
  // element ends its drag), the others are put around it.
  function paint(springing = false) {
    if (!host.data()) return;
    if (drag && !springing) { later = true; return; }
    later = false;
    paintBound();
    openSet();
    fold.sync();
    const m = model();
    const rows = rowsOf(m);
    const current = host.current();
    const held = drag ? [...el.querySelectorAll(".wk-trow")].find((n) => { const r = rowOf.get(n); return r && !r.pinned && (r.type === "folder" ? r.path : r.p?.path) === drag.path; }) : null;
    rowOf = new Map();
    const nodes = rows.map((row) => rowEl(row, current));
    if (held) {
      const at = nodes.findIndex((n) => (rowOf.get(n).type === "folder" ? rowOf.get(n).path : rowOf.get(n).p?.path) === drag.path && !rowOf.get(n).pinned);
      if (at >= 0) { rowOf.set(held, rowOf.get(nodes[at])); rowOf.delete(nodes[at]); nodes[at] = held; }
    }
    const pins = nodes.filter((node) => rowOf.get(node).pinned);
    const rest = nodes.filter((node) => !rowOf.get(node).pinned);
    const at = rest.findIndex((node) => rowOf.get(node).type === "folder");
    const group = pins.length > 0 && h("div", { role: "group", "aria-label": "고정", class: "wk-tgroup" },
      h("div", { class: "wk-tcap", "aria-hidden": "true" }, icon("pin", "s14"), "고정"), pins);
    if (held && held.parentNode === el && nodes.includes(held)) {
      for (const child of [...el.children]) if (child !== held) child.remove();
      const order = [...rest.slice(0, at < 0 ? rest.length : at), group, ...rest.slice(at < 0 ? rest.length : at)].filter(Boolean);
      const cut = order.indexOf(held);
      for (const n of order.slice(0, cut)) el.insertBefore(n, held);
      for (const n of order.slice(cut + 1)) el.append(n);
    } else {
      fill(el, rest.slice(0, at < 0 ? rest.length : at), group, rest.slice(at < 0 ? rest.length : at));
    }
    const all = [...el.querySelectorAll(".wk-trow")];
    const stop = all.find((node) => node.dataset.row === rowFocus)
      || all.find((node) => node.getAttribute("aria-selected") === "true") || all[0];
    for (const node of all) node.setAttribute("tabindex", node === stop ? "0" : "-1");
    fold.refresh();
    if (wanted && Date.now() - wanted.at > 2000) wanted = null;
    if (wanted) {
      const target = all.find((node) => node.dataset.row === wanted.id);
      // A row on a screen that is not shown yet (a phone, with the page over the list) waits for its turn.
      if (target && target.offsetParent !== null) {
        wanted = null;
        rowFocus = target.dataset.row;
        for (const node of all) node.setAttribute("tabindex", node === target ? "0" : "-1");
        target.focus();
      }
    }
  }

  // One folder opened or closed: only its rows come or go (the rest of a long tree is left as it is).
  function patch(change) {
    if (!change || drag || !host.data() || host.data().pages.length > (host.data().limits?.pages || 2000)) {
      if (change?.id && fold.isOpen(change.id)) {
        const first = host.data()?.pages.find((p) => p.folder === change.id);
        if (first) seek = `p:${first.path}`;
      }
      paint(!!drag);
      return;
    }
    const all = [...el.querySelectorAll(".wk-trow")];
    const node = all.find((n) => { const r = rowOf.get(n); return r?.type === "folder" && !r.pinned && r.path === change.id; });
    if (!node) { paint(); return; }
    const level = Number(node.getAttribute("aria-level"));
    const stale = [];
    for (let i = all.indexOf(node) + 1; i < all.length && Number(all[i].getAttribute("aria-level")) > level; i += 1) stale.push(all[i]);
    const lost = stale.some((n) => n.contains(document.activeElement));
    for (const n of stale) { rowOf.delete(n); n.remove(); }
    openSet();
    const list = rowsOf(model());
    const at = list.findIndex((r) => r.type === "folder" && r.path === change.id);
    if (at < 0) { paint(); return; }
    rowOf.set(node, list[at]);
    node.setAttribute("aria-expanded", String(list[at].open));
    const glyph = node.querySelector(".wk-tglyph use");
    if (glyph && !list[at].system) glyph.setAttribute("href", list[at].open ? "#i-folder-open" : "#i-folder");
    if (list[at].open) {
      const current = host.current(), fresh = [];
      for (let i = at + 1; i < list.length && list[i].level > list[at].level; i += 1) fresh.push(rowEl(list[i], current));
      node.after(...fresh);
    }
    if (lost) node.focus();
    if (!el.querySelector('.wk-trow[tabindex="0"]')) node.setAttribute("tabindex", "0");
    fold.refresh();
  }

  const rows = () => [...el.querySelectorAll(".wk-trow")];
  const rowNode = (id) => rows().find((node) => node.dataset.row === id) || null;

  function rove(node) {
    rowFocus = node.dataset.row;
    for (const other of rows()) other.setAttribute("tabindex", other === node ? "0" : "-1");
  }

  // Opens the folders above `path` (a page or a folder); `select` marks a folder; `focus` moves the keyboard to it.
  function reveal(path, { page = false, select = false, focus = true, own = false } = {}) {
    host.showTree?.();
    if (dirOf(path)) fold.open(dirOf(path), { quiet: true });
    if (own) fold.open(path, { quiet: true });
    fold.reveal(page ? `p:${path}` : path, { quiet: true, flash: false });
    if (select) selected = path;
    else if (page) selected = null;
    if (page) seek = `p:${path}`;
    if (focus) wanted = { id: page ? `p:${path}` : `f:${path}`, at: Date.now() };
    paint();
    if (select) host.changed?.();
  }

  function toggle(path, force) {
    if (force === undefined) fold.toggle(path); else fold.set(path, force);
  }

  // --- the keyboard and the pointer -----------------------------------------------------------

  function activate(row) {
    if (row.type === "trash") { openTrash(); return; }
    if (row.type === "page") {
      selected = null;
      host.open(row.p.path);
      return;
    }
    selected = row.path;
    toggle(row.path);
    host.changed?.();
  }

  function onKey(e) {
    if (e.isComposing || e.keyCode === 229) return;
    const node = e.target.closest?.(".wk-trow");
    if (!node || e.altKey) return;
    if (e.ctrlKey || e.metaKey) {
      const here = rowOf.get(node);
      if (!here || e.shiftKey || !["KeyX", "KeyV", "KeyA"].includes(e.code)) return;
      if (e.code === "KeyX" && selectable(here)) { clip = sel.size && sel.has(keyOf(here)) ? picked() : [itemOf(here)]; paint(); toast(`${num(clip.length)}개를 잘라냈습니다. 놓을 폴더에서 Ctrl+V 를 누르세요.`); }
      else if (e.code === "KeyV") pasteInto(here);
      else if (e.code === "KeyA") { sel.all(order()); repaint(); }
      e.preventDefault();
      return;
    }
    if (e.target.matches(".wk-more") && (e.key === "Enter" || e.key === " ")) return;  // the ⋯ button itself
    const row = rowOf.get(node);
    if (!row) return;
    const list = rows(), i = list.indexOf(node);
    // A move of the keyboard: with nothing chosen, the row it reaches is where a Shift range starts.
    const go = (target) => { const r = target && rowOf.get(target); if (r && selectable(r) && !sel.size) sel.place(keyOf(r)); target?.focus(); };
    const level = Number(node.getAttribute("aria-level"));
    const folder = row.type === "folder";
    const menuKey = e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey);
    if (e.shiftKey && (e.key === "ArrowDown" || e.key === "ArrowUp") && selectable(row)) {
      const to = list[i + (e.key === "ArrowUp" ? -1 : 1)];
      if (!to || !rowOf.get(to) || !selectable(rowOf.get(to))) return;
      if (!sel.size || !sel.anchor) sel.place(keyOf(row));
      rowFocus = to.dataset.row;
      rangeTo(to);   // drawn anew: the keyboard goes to the new element of the same row
    } else if (e.key === "Escape" && (sel.size || selecting || clip.length)) { clip = []; endPick(); }
    else if (e.key === "ArrowDown") go(list[i + 1]);
    else if (e.key === "ArrowUp") go(list[i - 1]);
    else if (e.key === "Home") go(list[0]);
    else if (e.key === "End") go(list[list.length - 1]);
    else if (e.key === "ArrowRight") {
      if (folder && !row.open) toggle(row.path, true);
      else if (folder && Number(list[i + 1]?.getAttribute("aria-level")) > level) go(list[i + 1]);
    } else if (e.key === "ArrowLeft") {
      if (folder && row.open) toggle(row.path, false);
      else go(list.slice(0, i).reverse().find((r) => Number(r.getAttribute("aria-level")) < level));
    } else if ((e.key === "Enter" || e.key === " ") && !(selecting && selectable(row))) activate(row);
    else if (e.key === "F2") rename(row);
    else if (e.key === "Delete") { if (sel.size > 1 && sel.has(keyOf(row))) deleteMany(picked()); else remove(row); }
    else if ((e.key === "Enter" || e.key === " ") && selecting && selectable(row)) togglePick(row);
    else if (menuKey) menu(node);
    else if (e.key.length === 1) {
      // type-ahead: letters typed within 700 ms make one prefix
      const now = Date.now();
      typed = now - typedAt > 700 ? e.key : typed + e.key;
      typedAt = now;
      const names = list.map((n) => n.querySelector(".wk-tname").textContent.toLocaleLowerCase());
      const prefix = typed.toLocaleLowerCase();
      const same = [...prefix].every((c) => c === prefix[0]);
      const start = same && prefix.length > 1 ? i : i + (prefix.length === 1 ? 1 : 0);
      const key = same ? prefix[0] : prefix;
      let found = -1;
      for (let k = 0; k < names.length; k += 1) {
        const at = (start + k + names.length) % names.length;
        if (names[at].startsWith(key)) { found = at; break; }
      }
      if (found < 0) return;
      go(list[found]);
    } else return;
    e.preventDefault();
  }

  function onClick(e) {
    const node = e.target.closest?.(".wk-trow");
    const row = node && rowOf.get(node);
    if (!row) return;
    if (e.target.closest(".wk-more")) { menu(node); return; }
    node.focus({ preventScroll: true });  // Safari does not focus on click by itself
    rove(node);
    if (swallow) { swallow = false; return; }
    if (selectable(row) && e.shiftKey) { rangeTo(node, e.ctrlKey || e.metaKey); return; }
    if (selectable(row) && (e.ctrlKey || e.metaKey || (selecting && !e.target.closest(".wk-tchev")))) { togglePick(row); return; }
    if (!selecting) {   // a plain click: nothing stays chosen, and a later Shift+click starts here
      const had = sel.size > 0;
      if (selectable(row)) sel.place(keyOf(row)); else sel.clear();
      if (had) repaint();
    }
    activate(row);
  }

  function onContext(e) {
    const node = e.target.closest?.(".wk-trow");
    if (!node || !rowOf.get(node)) return;
    if (press || FINE.matches === false) { e.preventDefault(); return; }  // a long press is ours (below)
    if (macToggle(e) && selectable(rowOf.get(node))) { e.preventDefault(); node.focus({ preventScroll: true }); togglePick(rowOf.get(node)); return; }
    e.preventDefault();
    node.focus({ preventScroll: true });
    rove(node);
    menu(node, e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : undefined);
  }

  // --- the row menu (design 4.2) ----------------------------------------------------------------

  function menu(node, at) {
    const row = rowOf.get(node);
    if (!row || row.type === "trash") return;
    const m = model();
    const item = itemOf(row, m);
    const anchor = node.querySelector(".wk-more") || node;
    let items;
    if (sel.size > 1 && selectable(row) && sel.has(keyOf(row))) {
      items = bulkItems(picked());
    } else if (row.type === "page" && row.p.kind === "index") {
      items = [{ label: "열기", icon: "doc", onSelect: () => activate(row) }];
    } else if (row.type === "page") {
      const p = row.p, pinned = (host.data().pinned || []).includes(p.path);
      items = [
        { label: "열기", icon: "doc", onSelect: () => activate(row) },
        app.canSplit?.() && { label: "대화 옆에 열기", icon: "window", onSelect: () => app.beside("n:" + p.path) },
        { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => rename(row) },
        { label: "옮기기…", icon: "move", onSelect: () => moveDialog(item) },
        { label: "여러 개 선택", icon: "list-check", onSelect: () => { selecting = true; togglePick(row); } },
        { label: "복사본 만들기", icon: "copy", onSelect: () => duplicate(item) },
        !p.built && p.kind !== "index" && { label: typeOf(p.path) === "mdx" ? "마크다운으로 바꾸기" : "MDX로 바꾸기", icon: "edit",
          onSelect: () => convertDialog(item) },
        { label: pinned ? "고정 해제" : "고정", icon: "pin", onSelect: () => pin(p, !pinned) },
        { label: "이 노트의 활동", icon: "history", onSelect: () => activity(app, "wiki", p.path) },
        ...ao.itemItems("wiki", [p.path]),
        { label: "마인드맵 만들기", icon: "mindmap", onSelect: () => host.mindmap({ type: "notes", paths: [p.path] }, { what: `노트 '${p.title}'`, title: p.title }) },
        "sep",
        p.built && (p.status === "rejected"
          ? { label: "되살리기", icon: "history", onSelect: () => host.restore(p) }
          : { label: "사용 안 함", icon: "archive", onSelect: () => host.reject(p) }),
        { label: "삭제", icon: "trash", danger: true, hint: "Delete", onSelect: () => remove(row) },
      ];
    } else if (row.system) {
      items = [{ label: "새 노트", icon: "plus", onSelect: () => newNote({ folder: row.path }) },
        { label: "HTML 파일 올리기", icon: "up", onSelect: () => uploadHtml({ folder: row.path }) }, ...fold.menuItems(row.path)];
    } else {
      items = [
        { label: "새 노트", icon: "plus", onSelect: () => newNote({ folder: row.path }) },
        { label: "HTML 파일 올리기", icon: "up", onSelect: () => uploadHtml({ folder: row.path }) },
        segments(row.path).length < LEVELS && { label: "새 폴더", icon: "folder-plus", onSelect: () => newFolder({ parent: row.path }) },
        ...fold.menuItems(row.path),
        { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => rename(row) },
        { label: "옮기기…", icon: "move", onSelect: () => moveDialog(item) },
        { label: "여러 개 선택", icon: "list-check", onSelect: () => { selecting = true; togglePick(row); } },
        clip.length > 0 && { label: "여기에 붙여넣기", icon: "move", hint: "Ctrl+V", onSelect: () => pasteInto(row) },
        ...ao.folderItems("wiki", row.path, folderName(row.path)),
        { label: "이 폴더로 마인드맵 만들기", icon: "mindmap", onSelect: () => host.mindmap({ type: "folder", path: row.path }, { what: `폴더 '${folderName(row.path)}'의 노트`, title: folderName(row.path) }) },
        "sep",
        { label: "삭제", icon: "trash", danger: true, hint: "Delete", onSelect: () => remove(row) },
      ];
    }
    if (row.type === "folder" && sel.size <= 1) {
      items.splice(1, 0, { label: "이 폴더의 활동", icon: "history", onSelect: () => activity(app, "wiki", row.path) });
    }
    openMenu(anchor, items, { at });
  }

  // --- drag (desktop, the pattern of explorer.js) -----------------------------------------------

  function dropOf(e) {
    const under = e.target.nodeType === 1 ? e.target : e.target.parentElement;
    const node = under?.closest?.(".wk-trow");
    const row = node && rowOf.get(node);
    return row?.type === "folder" ? { row, node } : null;
  }

  const stopHover = () => fold.dragOver(null);

  function outline(node) {
    for (const old of el.querySelectorAll(".wk-drop")) if (old !== node) old.classList.remove("wk-drop");
    node?.classList.add("wk-drop");
  }

  function endDrag(dropped = null) {
    stopHover();
    outline(null);
    drag = null;
    refused = "";
    fold.dragEnd(dropped);  // a folder the drag opened closes again, except the one dropped into
    if (later) paint();
  }

  function onDragStart(e) {
    const node = e.target.closest?.(".wk-trow");
    const row = node && rowOf.get(node);
    if (!row || !FINE.matches || row.pinned || row.system) { e.preventDefault(); return; }
    drag = itemOf(row);
    dragMany = sel.has(keyOf(row)) && sel.size > 1 ? picked() : [];
    refused = "";
    e.dataTransfer.setData(TYPE, row.id);
    e.dataTransfer.effectAllowed = "move";
  }

  function onDragOver(e) {
    if (!drag || !e.dataTransfer.types.includes(TYPE)) return;
    const over = dropOf(e), row = over?.row;
    fold.dragOver(row && !row.open && !within(row.path, drag.path) ? row.path : null);
    const result = row ? verdict(drag, row.path, model()) : { ok: false, say: null };
    refused = row && !result.ok && result.say ? result.say : "";
    outline(row && result.ok ? over.node : null);
    if (!result.ok) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
  }

  function onDrop(e) {
    if (!drag) return;
    e.preventDefault();
    const row = dropOf(e)?.row, item = drag;
    const result = row ? verdict(item, row.path, model()) : { ok: false };
    const many = dragMany;
    endDrag(row?.path ?? null);
    if (row && many.length > 1) moveMany(many, row.path);
    else if (row && result.ok) moveTo(item, row.path);
  }

  function onDragEnd(e) {
    // A drop that was refused for a reason: say it, as the server would.
    if (refused && e.dataTransfer?.dropEffect === "none") toast(refused, { ms: 6000 });
    endDrag();
  }

  // --- changes -----------------------------------------------------------------------------------

  // The sha the person saw: the open page's (or its edit's base), so that a change made elsewhere meanwhile is refused.
  // Only a page that is not open is read now.
  const pageSha = async (api, path) => host.heldSha?.(path) || (await api(`/pages/${urlOf(path)}`)).sha;

  // The two-step of a rename or a move: ask what the links would do (dry), let the person decide, then do it.
  // `release`: closes the dialog the person is in; the preview opens after it is gone (one dialog element serves
  // all, and a close that is still on its way would end the preview too).
  async function change(api, route, body, word, release, what = "") {
    const dry = await api(route, "POST", { ...body, links: true, dry: true });
    let links = true;
    const asked = !!dry.changed?.length;
    if (asked) {
      await release?.();
      const choice = await previewLinks(dry.changed, word, what);
      if (!choice) return null;
      ({ links } = choice);
    }
    let done;
    try {
      done = await api(route, "POST", { ...body, links });
    } catch (error) {
      // The preview took the place of the dialog the person was in: a refusal is told in a toast instead.
      if (!asked) throw error;
      say(error);
      host.reload();
      return null;
    }
    if (done.failed?.length) toast(`링크 ${num(done.failed.length)}곳을 고치지 못했습니다`, { ms: 6000 });
    return done;
  }

  function previewLinks(changed, word, what) {
    return new Promise((resolve) => {
      let answered = false;
      // The answer is given by the buttons; a `close` that is still on its way from the dialog this one replaced
      // (the element is open again by then) is not an answer.
      const answer = (value) => { if (!answered) { answered = true; resolve(value); } };
      const box = h("input", { type: "checkbox", checked: true, id: "wt-links", "data-key": "wt-links" });
      const go = h("button", { type: "submit", class: "btn primary", autofocus: true, "data-key": "wt-links-ok" }, word);
      const dialog = openDialog({
        title: "링크도 함께 고치기",
        body: [what && h("p", { class: "wk-what" }, what), h("p", { class: "help" }, "링크가 바뀌는 문서"),
          h("ul", { class: "wk-linklist" }, changed.map((c) => h("li", null, h("span", { class: "wk-ltitle" }, String(c.title || c.path)),
            h("span", { class: "wk-ln" }, `${num(Number(c.count) || 0)}곳`)))),
          h("label", { class: "check", for: "wt-links" }, box, h("span", null, "링크도 함께 고치기"))],
        footer: [btn("취소", () => { answer(null); dialog.close(); }), go],
        onSubmit: () => { answer({ links: box.checked }); dialog.close(); },
        onClose: () => { if (!document.getElementById("dlg").open) answer(null); },
      });
    });
  }

  // After a change: the listing again, the open page followed to its new path, the keyboard on the row.
  // `titles`: [old, new] of a page renamed, so that an open text follows the heading the server changed.
  async function settle(turn, { gone = "", from = "", to = "", focus = "", page = false, folder = false, titles = null } = {}) {
    if (turn !== app.state.turn) return;
    host.leaving?.(gone || from);   // the old path is not read again while the listing is refreshed
    await host.reload();
    host.leaving?.("");
    if (turn !== app.state.turn) return;
    const now = host.current();
    if (from && to) host.moved?.(from, to, titles);  // typed text in an open page follows it
    if (gone && now && within(now, gone)) host.closed();
    else if (from && to && from === to && now && within(now, from)) host.refresh?.();
    else if (from && to && now && within(now, from)) host.open(to + now.slice(from.length));
    if (focus) reveal(focus, { page, select: folder && !page, own: false, focus: true });
    else paint();
    app.treeChanged?.("wiki");   // other windows read the tree again
  }

  function rekey(from, to) {
    fold.remap(from, to);
    if (selected && within(selected, from)) selected = to + selected.slice(from.length);
  }

  async function moveTo(item, to, { quiet = false } = {}) {
    const { turn, api } = treeAction(), from = item.path;
    // A move rewrites the page's own links on the server: typed text is written first, or the move does not happen.
    if (host.flushUnder && !(await host.flushUnder(from))) {
      toast("저장하지 못한 글이 있어 옮기지 않았습니다.");
      return false;
    }
    host.leaving?.(from);   // no save by the old address meanwhile
    try {
      const body = { path: from, type: item.type, to };
      if (item.type === "page") body.sha = await pageSha(api, from);
      const done = await change(api, "/tree/move", body, "옮기기", undefined,
        `'${item.title}' → '${to ? folderName(to) : "위키 맨 위"}'`);
      if (!done) return false;
      if (turn !== app.state.turn) return true;
      if (item.type === "folder") rekey(from, done.path);
      await settle(turn, { from, to: done.path, focus: done.path, page: item.type === "page", folder: item.type === "folder" });
      if (quiet) return true;
      const where = to ? folderName(to) : "위키 맨 위";
      undoToast(turn, `${item.title}${objectParticle(item.title)} ${where}${toParticle(where)} 옮겼습니다`,
        () => undoMove({ ...item, path: done.path }, dirOf(from)));
      return true;
    } catch (error) {
      if (turn === app.state.turn) { say(error); host.reload(); }
      return false;
    } finally {
      host.leaving?.("");
    }
  }

  async function undoMove(item, back) {
    const ok = await moveTo(item, back, { quiet: true });
    if (ok) toast("되돌렸습니다");
  }

  async function duplicate(item) {
    const { turn, api } = treeAction();
    if (host.flushUnder && !(await host.flushUnder(item.path))) {
      toast("저장하지 못한 글이 있어 복사본을 만들지 않았습니다.");
      return;
    }
    try {
      const made = await api("/tree/duplicate", "POST", { path: item.path });
      if (turn !== app.state.turn) return;
      await settle(turn, { focus: made.path, page: true });
      toast("만들었습니다");
    } catch (error) {
      if (turn === app.state.turn) say(error);
    }
  }

  async function pin(p, pinned) {
    const { api } = treeAction();
    try {
      const done = await api("/pin", "POST", { path: p.path, pinned });
      host.data().pinned = done.pinned || [];
      paint();
    } catch (error) {
      say(error);
    }
  }

  // The row the keyboard goes to when `row` is gone: the next one, else the one before.
  function neighbour(row) {
    const list = rows(), at = list.findIndex((node) => rowOf.get(node) === row);
    const near = list[at + 1] || list[at - 1];
    return near ? near.dataset.row : "";
  }

  function remove(row) {
    if (row.type === "trash" || (row.type === "page" && row.p.kind === "index")) return;
    if (row.type === "folder" && row.system) return;
    deleteDialog(itemOf(row), neighbour(row));
  }

  function rename(row) {
    if (row.type === "trash" || (row.type === "page" && row.p.kind === "index")) return;
    if (row.type === "folder" && row.system) return;
    renameDialog(itemOf(row));
  }

  // --- dialogs -----------------------------------------------------------------------------------

  // The folders a new page can go to, and the one offered first.
  function noteFolders(folder) {
    const m = model();
    const open = host.current();
    const wantedFolder = folder ?? selected ?? (open ? dirOf(open) : "");
    const list = folderList(m);
    const options = list.map(({ path }) => ({ value: path, text: folderLabel(path) }));
    if (!list.some(({ path }) => path === "노트")) options.push({ value: "", text: "노트" });  // made by the first note
    const start = options.some((o) => o.value === wantedFolder && wantedFolder !== "") ? wantedFolder
      : list.some(({ path }) => path === "노트") ? "노트" : "";
    return { options, start };
  }

  // A click on the cached list can beat the directory refresh on entering the wiki.
  // Update only this dialog's destinations, keeping the title, template and format intact.
  let refreshLocation = null;
  function newNote({ folder, title = "", type = "md", previous = null } = {}) {
    let { options, start } = noteFolders(folder);
    const input = h("input", { type: "text", id: "wt-title", maxlength: "120", autocomplete: "off", value: title, autofocus: true, "data-key": "wt-title" });
    const where = h("select", { id: "wt-where", "data-key": "wt-where" },
      options.map((o) => h("option", { value: o.value, selected: o.value === start }, o.text)));
    const refresh = () => {
      if (turn !== app.state.turn || !where.closest("dialog[open]")) return;
      const next = noteFolders().options;
      if (next.length === options.length && next.every((o, i) => o.value === options[i].value)) return;
      const before = where.selectedIndex < 0 ? null : where.value;
      options = next;
      fill(where, options.map(o => h("option", { value: o.value }, o.text)));
      // The default "노트" location uses an empty value until the first note is created.
      if (before === null) where.selectedIndex = -1;
      else if (before === "" || before === "노트") where.value = options.some(o => o.value === "노트") ? "노트" : "";
      else where.value = before;
      if (where.value !== before || where.selectedIndex < 0) where.dispatchEvent(new Event("change"));
    };
    const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, "만들기");
    const { turn, api } = treeAction(), shut = shutting();
    // The model writes the first text of a new page: the same choices, asked in its own dialog.
    const draft = btn("AI에게 초안 시키기", async () => {
      if (where.selectedIndex < 0) { where.focus(); return; }
      const chosen = { options, folder: where.value, title: input.value.trim(), type: chosenFormat() };
      await shut.close(dialog);   // the next dialog opens only after this one has said it is closed
      if (turn === app.state.turn) host.assistNew(chosen);
    }, { kind: "quiet wa-newai", glyph: "spark", attrs: { "data-key": "wt-ai" } });
    // The template manager takes over the single dialog. Retain this draft only for that round trip.
    function resume() {
      if (turn === app.state.turn && !document.querySelector("#dlg[open]")) {
        newNote({ folder: where.value, title: input.value, type: chosenFormat(), previous: template.snapshot() });
      }
    }
    const templates = (path, method, body) => api("/templates" + path, method, body);
    const template = templateField(templates, input, where, { previous,
      manage: () => manageTemplates(templates, resume, dialog.form).catch(say) });
    // the folder chosen here is kept as it is while the dialog is open: organising does not rename or move it
    const project = app.state.id;
    const holdFolder = () => hold("wiki-new", project, "wiki", { folders: where.value ? [where.value] : [] });
    where.addEventListener("change", holdFolder);
    holdFolder();
    // 형식: 마크다운 or MDX (design mdx §6.2); MDX is not offered in the folders askdb builds (D3)
    const formats = ["md", "mdx"].map((value) => h("label", null,
      h("input", { type: "radio", name: "wt-format", value, checked: value === type, "data-key": `wt-format-${value}` }),
      h("span", null, value === "md" ? "마크다운" : "MDX")));
    const format = h("div", { class: "field", "data-key": "wt-format" }, h("label", { id: "wt-format-label" }, "형식"),
      h("div", { class: "seg", role: "radiogroup", "aria-labelledby": "wt-format-label" }, formats));
    const chosenFormat = () => (format.querySelector("input:checked")?.value === "mdx" && !SYSTEM[where.value] ? "mdx" : "md");
    const missing = h("p", { role: "alert", hidden: true }, "선택한 폴더가 없습니다. 위치를 다시 선택하세요.");
    const showFormat = () => {
      format.hidden = !!SYSTEM[where.value];
      missing.hidden = where.selectedIndex >= 0;
    };
    where.addEventListener("change", showFormat);
    showFormat();
    const dialog = openDialog({
      onClose: (...args) => {
        if (refreshLocation === refresh) refreshLocation = null;
        release("wiki-new");
        return shut.onClose(...args);
      },
      title: "새 노트",
      body: [field("제목", input, "wt-title"), field("위치", where, "wt-where"), missing, format, ...template.nodes],
      footer: [draft, btn("취소", () => dialog.close()), submit],
      onSubmit: () => {
        if (where.selectedIndex < 0) { where.focus(); return; }
        if (!input.value.trim()) { dialog.setError(new Error(EMPTY_NAME)); input.focus(); return; }
        busy(submit, async () => {
          dialog.setError(null);
          const made = await api("/tree/note", "POST", { folder: where.value, title: input.value, template: template.value(),
            type: chosenFormat() });
          if (turn !== app.state.turn) return;
          await shut.close(dialog);
          await settle(turn, { focus: made.path, page: true });
          toast("만들었습니다");
          host.open(made.path);
        }).catch((error) => dialog.setError(error));
      },
    });
    refreshLocation = refresh;
  }

  // An HTML file becomes a note that shows it (design wiki html 7.2): the file is stored, then the note is made.
  // The last one made is opened. A file whose note could not be made is left to the sweep of unused files.
  function uploadHtml({ folder } = {}) {
    const { start } = noteFolders(folder);
    const { turn, api } = treeAction();
    const picker = h("input", { type: "file", multiple: true, hidden: true, accept: ".html,.htm,text/html",
      "data-key": "wk-html-file" });
    picker.addEventListener("cancel", () => picker.remove());
    picker.addEventListener("change", async () => {
      const files = [...picker.files].slice(0, MAX_HTML_FILES);
      picker.remove();
      const replies = [];
      let last = "";
      try {
        for (const file of files) {
          if (turn !== app.state.turn) return;
          if (!/\.html?$/i.test(file.name)) {
            toast(`HTML 파일(.html, .htm)만 올릴 수 있습니다.${/\.mht(?:ml)?$/i.test(file.name) ? " (MHT 파일은 지원하지 않습니다.)" : ""}`);
            continue;
          }
          const reply = await api("/html", "POST", file);
          const title = file.name.replace(/\.html?$/i, "").trim().slice(0, 120) || "HTML 문서";
          const made = await api("/tree/note", "POST", { folder: start, title, html: reply.name });
          replies.push(reply);
          last = made.path;
        }
      } catch (error) {
        if (turn === app.state.turn) say(error);
      }
      if (turn !== app.state.turn || !last) return;
      await settle(turn, { focus: last, page: true });
      toast(docNotice(replies), { ms: 10000 });
      host.open(last);
    });
    document.body.append(picker);
    picker.click();
  }

  function newFolder({ parent } = {}) {
    const m = model();
    const open = host.current();
    const choices = folderList(m, { people: true }).filter(({ path }) => segments(path).length < LEVELS);
    const current = parent ?? (selected && !m.system.has(segments(selected)[0]) ? selected : open ? dirOf(open) : "");
    const start = choices.some(({ path }) => path === current) ? current : "";
    const input = h("input", { type: "text", id: "wt-name", maxlength: "60", autocomplete: "off", autofocus: true, "data-key": "wt-name" });
    const where = h("select", { id: "wt-where", "data-key": "wt-where" }, [{ path: "", text: "위키 맨 위" },
      ...choices.map(({ path }) => ({ path, text: folderLabel(path) }))].map((o) =>
      h("option", { value: o.path, selected: o.path === start }, o.text)));
    const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, "만들기");
    const { turn, api } = treeAction(), shut = shutting();
    const dialog = openDialog({
      onClose: shut.onClose,
      title: "새 폴더",
      body: [field("이름", input, "wt-name"), field("위치", where, "wt-where")],
      footer: [btn("취소", () => dialog.close()), submit],
      onSubmit: () => {
        if (!input.value.trim()) { dialog.setError(new Error(EMPTY_NAME)); input.focus(); return; }
        busy(submit, async () => {
          dialog.setError(null);
          const made = await api("/tree/folder", "POST", { parent: where.value, name: input.value });
          if (turn !== app.state.turn) return;
          await shut.close(dialog);
          if (where.value) fold.open(where.value, { quiet: true });
          await settle(turn, { focus: made.path, folder: true });
          toast("만들었습니다");
        }).catch((error) => dialog.setError(error));
      },
    });
  }

  function renameDialog(item) {
    const page = item.type === "page";
    const input = h("input", { type: "text", id: "wt-name", maxlength: page ? "120" : "60", autocomplete: "off",
      value: item.title, autofocus: true, "data-key": "wt-name" });
    const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, "바꾸기");
    const { turn, api } = treeAction(), shut = shutting();
    const dialog = openDialog({
      onClose: shut.onClose,
      title: "이름 바꾸기",
      body: [field(page ? "제목" : "이름", input, "wt-name"),
        page && item.built && h("p", { class: "help" }, "AI가 만든 문서는 제목만 바뀝니다. 파일 이름은 그대로입니다.")],
      footer: [btn("취소", () => dialog.close()), submit],
      onSubmit: () => {
        const value = input.value.trim();
        if (!value) { dialog.setError(new Error(EMPTY_NAME)); input.focus(); return; }
        if (value === item.title) { dialog.close(); return; }
        busy(submit, async () => {
          dialog.setError(null);
          // Typed text is written first. A folder's new name goes into path-form links inside it: unwritten text
          // would put the old name back, so the folder waits; a page's own text follows the new name.
          if (host.flushUnder && !(await host.flushUnder(item.path)) && !page) {
            dialog.setError(new Error("저장하지 못한 글이 있어 이름을 바꾸지 않았습니다."));
            return;
          }
          host.leaving?.(item.path);
          const body = { path: item.path, type: item.type, [page ? "title" : "name"]: value };
          if (page) body.sha = await pageSha(api, item.path);
          const done = await change(api, "/tree/rename", body, "바꾸기", () => shut.close(dialog), `'${item.title}' → '${value}'`);
          if (!done) return;
          if (turn !== app.state.turn) return;
          await shut.close(dialog);
          if (!page) rekey(item.path, done.path);
          await settle(turn, { from: item.path, to: done.path, focus: done.path, page, folder: !page,
            titles: page && !item.built ? [item.title, value] : null });
          toast("이름을 바꿨습니다");
        }).catch((error) => dialog.setError(error)).finally(() => host.leaving?.(""));
      },
    });
    input.select();
  }

  // 형식 바꾸기 (docs/design-mdx.md §6.6): `.md` <-> `.mdx`. The server is asked what would change first (dry), and the
  // person sees it: the symbols that get a `\`, the notes of the lowering, the links of other pages that are fixed.
  async function convertDialog(item) {
    if (item.type !== "page" || item.built) return;
    const from = item.path, to = typeOf(from) === "mdx" ? "md" : "mdx";
    const { turn, api } = treeAction();
    // as a rename: typed text is written first, or nothing is changed
    if (host.flushUnder && !(await host.flushUnder(from))) { toast("저장하지 못한 글이 있어 형식을 바꾸지 않았습니다."); return; }
    let plan;
    try {
      plan = await api("/tree/convert", "POST", { path: from, to, sha: await pageSha(api, from), dry: true, links: true });
    } catch (error) { say(error); return; }
    if (turn !== app.state.turn) return;
    const words = to === "mdx"
      ? [plan.escaped > 0 ? `기호 ${num(plan.escaped)}곳 앞에 \\ 를 붙입니다. 마크다운으로 쓴 글이 그대로 보입니다.` : "붙일 기호가 없습니다. 글은 그대로입니다.",
        "MDX 노트는 원문으로 편집합니다. 파일 이름은 .mdx 로 바뀝니다."]
      : ["MDX 컴포넌트는 일반 마크다운으로 바뀌며 되돌리려면 이전 버전에서 복원합니다.",
        "파일 이름은 .md 로 바뀝니다."];
    const notes = (plan.notes || []).slice(0, 30).map((note) => h("li", null, noteText(note)));
    const linked = plan.changed?.length || 0;
    const box = h("input", { type: "checkbox", checked: true, id: "wt-conv-links", "data-key": "wt-conv-links" });
    const preview = typeof plan.text === "string"
      ? h("details", { class: "wk-conv-text" }, h("summary", null, "바뀔 글 보기"),
        h("pre", { class: "wk-mdx-source" }, h("code", null, plan.text.length > 6000 ? `${plan.text.slice(0, 6000)}\n…` : plan.text)))
      : null;
    const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, to === "mdx" ? "MDX로 바꾸기" : "마크다운으로 바꾸기");
    const shut = shutting();
    const dialog = openDialog({
      onClose: shut.onClose,
      title: to === "mdx" ? "MDX로 바꾸기" : "마크다운으로 바꾸기",
      body: [h("p", null, `'${item.title}'`), ...words.map((word) => h("p", { class: "help" }, word)),
        notes.length > 0 && h("div", { class: "field" }, h("p", { class: "help" }, `알림 ${num(plan.notes.length)}건`), h("ul", { class: "wk-conv-notes" }, notes)),
        linked > 0 && h("label", { class: "check" }, box, ` 다른 문서 ${num(linked)}개의 링크도 함께 고칩니다`),
        preview],
      footer: [btn("취소", () => dialog.close()), submit],
      onSubmit: () => {
        busy(submit, async () => {
          dialog.setError(null);
          host.leaving?.(from);
          const done = await api("/tree/convert", "POST", { path: from, to, sha: await pageSha(api, from), links: linked > 0 ? box.checked : true });
          if (turn !== app.state.turn) return;
          if (done.failed?.length) toast(`링크 ${num(done.failed.length)}곳을 고치지 못했습니다`, { ms: 6000 });
          await shut.close(dialog);
          await settle(turn, { from, to: done.path, focus: done.path, page: true });
          toast(to === "mdx" ? "MDX 노트로 바꿨습니다" : "마크다운 노트로 바꿨습니다");
        }).catch((error) => dialog.setError(error)).finally(() => host.leaving?.(""));
      },
    });
  }

  function moveDialog(item) {
    const m = model();
    const list = folderList(m, { people: false });
    const rowsOfChoices = [];
    if (item.type === "folder" && dirOf(item.path)) rowsOfChoices.push({ path: "", depth: 0, top: true });
    for (const { path, depth } of list) rowsOfChoices.push({ path, depth });
    const radios = rowsOfChoices.map((c, i) => {
      const result = verdict(item, c.path, m);
      const here = dirOf(item.path) === c.path;
      // The folder the item is in stays choosable (it is where the keyboard starts); choosing it moves nothing.
      const input = h("input", { type: "radio", name: "wt-to", value: c.path, id: `wt-to-${i}`, disabled: !result.ok && !here,
        checked: here, autofocus: here, "data-key": `wt-to ${c.path}` });
      const row = h("label", { class: "wk-pick", "data-kind": "folder", for: `wt-to-${i}` }, input,
        icon(c.top ? "book" : m.system.has(c.path) ? "book" : "folder", "kind-ico"), h("span", { class: "tk-word" }, "폴더 "),
        h("span", { class: "wk-pickname" }, c.top ? "위키 맨 위" : folderName(c.path)),
        here && h("span", { class: "wk-here" }, "지금 여기"));
      row.style.setProperty("--wk-depth", String(c.depth));
      return { c, input, row, here, system: !c.top && m.system.has(segments(c.path)[0] || "") };
    });
    // The four folders askdb keeps are set apart under a caption, so that a stray ↓ into them is seen.
    const captionId = "wt-askdb-caption";
    const picks = [];
    for (let i = 0; i < radios.length; i += 1) {
      if (!radios[i].system) { picks.push(radios[i].row); continue; }
      let end = i;
      while (end + 1 < radios.length && radios[end + 1].system) end += 1;
      picks.push(h("div", { class: "wk-pickgroup", role: "group", "aria-labelledby": captionId },
        h("div", { class: "wk-tcap", id: captionId }, "askdb 폴더"), radios.slice(i, end + 1).map((r) => r.row)));
      i = end;
    }
    const choice = () => radios.find((r) => r.input.checked);
    const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok", disabled: true }, "옮기기");
    const { turn, api } = treeAction(), shut = shutting();
    const dialog = openDialog({
      onClose: shut.onClose,
      title: "옮기기",
      body: [h("p", { class: "wk-moving" }, `'${item.title}'${objectParticle(item.title)} 옮길 곳을 고르세요.`),
        item.built && h("p", { class: "help" }, BUILT_STAYS),
        h("fieldset", { class: "wk-picker", onchange: () => { const now = choice(); submit.disabled = !now || now.here; } },
          h("legend", { class: "sr" }, "옮길 곳"), picks)],
      footer: [btn("취소", () => dialog.close()), submit],
      onSubmit: () => {
        const chosen = choice();
        if (!chosen || chosen.here) return;
        busy(submit, async () => {
          dialog.setError(null);
          if (host.flushUnder && !(await host.flushUnder(item.path))) {
            dialog.setError(new Error("저장하지 못한 글이 있어 옮기지 않았습니다."));
            return;
          }
          host.leaving?.(item.path);
          const body = { path: item.path, type: item.type, to: chosen.c.path };
          if (item.type === "page") body.sha = await pageSha(api, item.path);
          const done = await change(api, "/tree/move", body, "옮기기", () => shut.close(dialog),
            `'${item.title}' → '${chosen.c.path ? folderName(chosen.c.path) : "위키 맨 위"}'`);
          if (!done) return;
          if (turn !== app.state.turn) return;
          await shut.close(dialog);
          if (item.type === "folder") rekey(item.path, done.path);
          await settle(turn, { from: item.path, to: done.path, focus: done.path, page: item.type === "page", folder: item.type === "folder" });
          const where = chosen.c.path ? folderName(chosen.c.path) : "위키 맨 위";
          undoToast(turn, `${item.title}${objectParticle(item.title)} ${where}${toParticle(where)} 옮겼습니다`,
            () => undoMove({ ...item, path: done.path }, dirOf(item.path)));
        }).catch((error) => dialog.setError(error)).finally(() => host.leaving?.(""));
      },
    });
    if (!radios.some((r) => r.here)) radios.find((r) => !r.input.disabled)?.input.focus({ preventScroll: true });
  }

  function deleteDialog(item, nextId) {
    deleteItems([item], nextId);
  }

  // The listing without `gone` (paths of pages and folders) at once; gives back the undo (treestore.js).
  function hide(gone) {
    const data = host.data(), before = { pages: data.pages, folders: data.folders, pinned: data.pinned };
    data.pages = withoutPaths(data.pages, gone);
    data.folders = withoutPaths(data.folders || [], gone);
    data.pinned = (data.pinned || []).filter((path) => !gone.some((g) => within(path, g)));
    paint();
    return () => { Object.assign(host.data(), before); paint(); };
  }

  const MAX_DELETE = 500;   // items in one request (web_wiki_organize.delete_many)

  // Handwritten and generated pages use the same trash. Discard only the edits actually removed.
  function deleteItems(items, nextId = "") {
    if (!items.length) return;
    const one = items.length === 1 ? items[0] : null;
    const folders = items.filter((i) => i.type === "folder");
    const inside = folders.reduce((n, i) => n + (i.count || 0), 0);
    const submit = h("button", { type: "submit", class: "btn danger", "data-key": "wt-ok" }, "삭제");
    const { turn, api } = treeAction(), shut = shutting();
    const shared = h("p", { hidden: true }, "공유 링크도 함께 꺼집니다. 되살려도 링크는 돌아오지 않습니다.");
    app.api(`${app.base()}/wiki/shares`).then((found) => {
      shared.hidden = !found.links.some((link) => items.some((i) => link.path === i.path || (i.type === "folder" && link.path.startsWith(`${i.path}/`))));
    }).catch(() => {});
    const dialog = openDialog({
      onClose: shut.onClose,
      guard: () => !submit.disabled,
      title: one ? "삭제" : "선택한 항목 삭제",
      body: [h("p", null, one ? `'${one.title}'${objectParticle(one.title)} 휴지통으로 옮길까요? 휴지통에서 되살릴 수 있습니다.`
        : `선택한 ${num(items.length)}개를 휴지통으로 옮길까요? 휴지통에서 되살릴 수 있습니다.`),
      inside > 0 && h("p", null, one ? `'${one.title}' 안의 문서 ${num(inside)}개도 함께 옮깁니다.` : `폴더 ${num(folders.length)}개 안의 문서 ${num(inside)}개도 함께 옮깁니다.`),
      items.some((item) => host.dirtyUnder(item.path)) && h("p", null, "저장하지 않은 변경은 사라집니다. 휴지통에서는 마지막 저장본만 복원할 수 있습니다."),
      shared],
      footer: [btn("취소", () => { if (!submit.disabled) dialog.close(); }, { attrs: { autofocus: true } }), submit],
      onSubmit: () => {
        busy(submit, async () => {
          dialog.setError(null);
          const gone = items.map((i) => i.path);
          const now = host.current();
          host.leaving?.(gone.find((g) => now && within(now, g)) || "");   // the open page is not saved or read meanwhile
          const done = { ids: [], removed: [], failed: [] };
          const pending = host.prepareDelete(gone);
          try {
            await host.listing.change({ optimistic: () => hide(gone), run: async () => {
              await pending.ready;
              for (let at = 0; at < items.length; at += MAX_DELETE) {
                const part = items.slice(at, at + MAX_DELETE).map((i) => {
                  const sha = i.type === "page" ? host.heldSha?.(i.path) : null;  // the sha the person saw, for an open page
                  return { path: i.path, type: i.type, ...(sha ? { sha } : {}) };
                });
                const got = await api("/tree/delete-many", "POST", { items: part });
                done.ids.push(...got.ids);
                done.removed.push(...(got.removed ?? part.filter((i) => !got.failed.some((f) => f.path === i.path)).map((i) => i.path)));
                done.failed.push(...got.failed);
              }
            } });
          } catch (error) {
            host.leaving?.("");
            await host.reload();   // what the server did before it failed is shown
            paint();
            app.treeChanged?.("wiki");
            throw error;
          } finally {
            pending.finish(done.removed);
            host.leaving?.("");
          }
          if (turn !== app.state.turn) return;
          await shut.close(dialog);
          const removed = done.removed;
          if (selected && removed.some((g) => within(selected, g))) selected = null;
          sel.prune((key) => !removed.some((g) => within(key.slice(2), g)));
          paintBar();
          if (nextId) wanted = { id: nextId, at: Date.now() };
          await afterMany(turn, [], removed);
          said(done.failed.filter((f) => f.code !== "not_found"));
          if (done.ids.length) {
            undoToast(turn, removed.length === 1 && one ? "휴지통으로 옮겼습니다" : `${num(removed.length)}개를 휴지통으로 옮겼습니다`, async () => {
              try {
                const back = [];
                for (const id of done.ids) back.push(await api(`/trash/${encodeURIComponent(id)}/restore`, "POST", {}));
                const turnBack = app.state.turn, [restored] = back;
                if (back.length === 1 && restored.path) {   // one item: shown again where it is, a .md or .mdx page or a folder
                  await settle(turnBack, { focus: restored.path, page: isPage(restored.path), folder: !isPage(restored.path) });
                } else {
                  await host.reload();
                  paint();
                }
                app.treeChanged?.("wiki");
                toast("되살렸습니다");
              } catch (error) { say(error); }
            });
          }
        }).catch((error) => dialog.setError(error));
      },
    });
  }

  // --- the trash ---------------------------------------------------------------------------------

  async function openTrash(focusKey = "") {
    const { turn, api } = treeAction();
    let found;
    try {
      found = await api("/trash");
    } catch (error) {
      say(error);
      return;
    }
    if (turn !== app.state.turn) return;
    const items = found.items || [], unused = found.unused || { count: 0, bytes: 0 };
    const act = async (button, work, after) => {
      try {
        await busy(button, work);
      } catch (error) {
        if (turn === app.state.turn) { say(error); host.reload(); }
        return;
      }
      if (turn !== app.state.turn) return;
      await host.reload();
      after?.();
    };
    const waiting = found.retired ? h("p", { class: "help" }, `지우기를 기다리는 원본 그림 ${num(found.retired)}개`) : null;
    const list = items.length === 0
      ? h("p", { class: "help wk-trashnone" }, "휴지통이 비어 있습니다.")
      : h("ul", { class: "wk-trashlist" }, items.map((item) => {
        const where = dirOf(String(item.path || ""));
        const meta = [where ? folderLabel(where) : "위키", item.deleted_at && when(item.deleted_at),
          item.type === "folder" || item.pages > 1 ? `문서 ${num(Number(item.pages) || 0)}개` : null, sizeText(item.bytes)]
          .filter(Boolean).join(" · ");
        const restore = btn("되살리기", (e) => act(e.currentTarget, async () => {
          const done = await api(`/trash/${encodeURIComponent(item.id)}/restore`, "POST", {});
          toast(done.path && done.path !== item.path ? `되살렸습니다 · ${folderLabel(stemOf(done.path))}` : "되살렸습니다");
        }, () => openTrash(`wk-t ${items[items.indexOf(item) + 1]?.id || items[items.indexOf(item) - 1]?.id || ""}`)),
        { kind: "small", attrs: { "data-key": `wk-t ${item.id}`, "aria-label": `${item.title} 되살리기` } });
        const purge = btn("완전히 지우기", async (e) => {
          const button = e.currentTarget;
          const yes = await confirmDialog({ title: "완전히 지우기", ok: "완전히 지우기", danger: true,
            text: `'${item.title}'${objectParticle(item.title)} 완전히 지울까요? 되살릴 수 없습니다.` });
          if (turn !== app.state.turn) return;
          if (!yes) { openTrash(`wk-tp ${item.id}`); return; }
          button.disabled = true;
          try {
            await api(`/trash/${encodeURIComponent(item.id)}/purge`, "POST", {});
          } catch (error) {
            say(error);
          }
          await host.reload();
          openTrash();
        }, { kind: "quiet small", attrs: { "data-key": `wk-tp ${item.id}`, "aria-label": `${item.title} 완전히 지우기` } });
        return h("li", { class: "wk-trashrow" },
          icon(item.type === "folder" ? "folder" : "doc"),
          h("div", { class: "wk-ttext" }, h("p", { class: "wk-ttitle" }, String(item.title)), h("p", { class: "wk-tmeta" }, meta)),
          h("div", { class: "wk-tacts" }, restore, purge));
      }));
    const footer = [];
    const closeButton = btn("닫기", () => dialog.close(), { attrs: { "data-key": "wk-t-close" } });
    if (unused.count > 0) {
      footer.push(btn(`쓰지 않는 그림·HTML ${num(unused.count)}개 정리`, async () => {
        const yes = await confirmDialog({ title: "쓰지 않는 그림·HTML 정리", ok: "옮기기",
          text: `쓰지 않는 그림·HTML ${num(unused.count)}개(${sizeText(unused.bytes)})를 휴지통으로 옮깁니다. 휴지통에서 되살릴 수 있습니다.` });
        if (turn !== app.state.turn) return;
        if (yes) {
          try {
            await api("/trash/unused", "POST", {});
            toast("휴지통으로 옮겼습니다");
          } catch (error) {
            say(error);
          }
          await host.reload();
        }
        openTrash();
      }, { kind: "quiet", attrs: { "data-key": "wk-t-unused" } }));
    }
    if (items.length > 0) {
      footer.push(btn("휴지통 비우기", async () => {
        const yes = await confirmDialog({ title: "휴지통 비우기", ok: "휴지통 비우기", danger: true,
          text: `휴지통의 ${num(items.length)}개를 모두 완전히 지웁니다. 되살릴 수 없습니다.` });
        if (turn !== app.state.turn) return;
        if (yes) {
          try {
            await api("/trash/purge", "POST", {});
            toast("휴지통을 비웠습니다");
          } catch (error) {
            say(error);
          }
          await host.reload();
        }
        openTrash();
      }, { kind: "quiet", attrs: { "data-key": "wk-t-empty" } }));
    }
    footer.push(closeButton);
    // Closed for good (not replaced by the next trash or confirm dialog): the keyboard goes back to the 휴지통 row, which
    // is found again by its key, because the tree may have been drawn anew meanwhile. The listener waits through the
    // `close` events of dialogs this one replaced (the element is open again by then).
    const dialog = openDialog({ title: `휴지통${items.length ? ` ${num(items.length)}` : ""}`, body: [list, waiting], footer });
    const shell = document.getElementById("dlg");
    const settled = () => {
      if (shell.open) return;
      shell.removeEventListener("close", settled);
      const back = [...document.querySelectorAll('[data-key="wk-trash"]')].find((node) => node.offsetParent !== null);
      back?.focus({ preventScroll: true });
    };
    shell.addEventListener("close", settled);
    const back = focusKey && dialog.form.querySelector(`[data-key="${escaped(focusKey)}"]`);
    (back || dialog.form.querySelector(".wk-trashrow .btn") || closeButton).focus({ preventScroll: true });
  }

  // --- several at once (the pattern of explorer.js): pick with Ctrl/Shift-click or 선택, then move, delete, pin ---------

  const selectable = (row) => (row.type === "page" && row.p.kind !== "index" && !row.pinned)
    || (row.type === "folder" && !row.system);
  const keyOf = (row) => (row.type === "folder" ? `f:${row.path}` : `p:${row.p.path}`);
  const sel = createSelection();   // keys of the chosen rows (selection.js); items are read from the listing when used
  let selecting = false, clip = [];
  let sortMode = "name";
  // The keys of the rows that can be chosen, as shown (a closed folder's rows are not there).
  const order = () => rows().map((n) => rowOf.get(n)).filter((r) => r && selectable(r)).map(keyOf);

  // The chosen items as the listing has them now (one that is gone is dropped); nothing inside a chosen folder.
  function picked() {
    const m = model(), out = [];
    const keys = topmost(sel.list(), (key) => { const up = dirOf(key.slice(2)); return up ? `f:${up}` : null; });
    for (const key of keys) {
      const path = key.slice(2);
      if (key.startsWith("p:")) {
        const p = m.byPath.get(path);
        if (p) out.push({ type: "page", path: p.path, title: p.title, built: !!p.built, p });
      } else if (m.known.has(path) && !m.system.has(path)) {
        out.push({ type: "folder", path, title: folderName(path), count: m.count.get(path) || 0, system: false });
      }
    }
    return out;
  }

  // Ctrl/Cmd+click: the first one keeps the row that was open or focused (the anchor).
  // Without an anchor yet (nothing clicked since the page opened), the open page is where it starts.
  const startOf = () => sel.anchor ?? (host.current() ? `p:${host.current()}` : null);

  function togglePick(row) {
    const base = !sel.size && order().includes(startOf()) ? startOf() : null;
    sel.toggle(keyOf(row), base);
    repaint();
  }

  // The tree is drawn anew (every row is a new element): the keyboard stays on its row.
  function repaint() {
    const had = el.contains(document.activeElement) || document.activeElement === document.body;
    const at = rowFocus;   // fill() puts the keyboard back on the old row's new element first; it goes on to this one
    wanted = null;   // the person moved on: a row an opened page asked for does not take the keyboard back
    paintBar();
    paint();
    if (had) rowNode(at)?.focus({ preventScroll: true });
  }

  function rangeTo(node, add = false) {
    const row = rowOf.get(node);
    if (!row || !selectable(row)) return;
    if (sel.anchor === null && !sel.size) sel.place(startOf());
    sel.range(keyOf(row), order(), { add });
    repaint();
  }

  function endPick() {
    selecting = false;
    sel.clear();
    repaint();
  }

  function setSortMode(mode) {
    sortMode = mode;
    app.setPref("wikiSort", mode);
    paint();
  }

  // After several changes: the listing again, an open page followed to where it went.
  async function afterMany(turn, moved, gone = []) {
    if (turn !== app.state.turn) return;
    const now0 = host.current();
    const own = moved.find((m) => now0 && within(now0, m.from)) || gone.find((g) => now0 && within(now0, g));
    host.leaving?.(typeof own === "string" ? own : own?.from || "");
    await host.reload();
    host.leaving?.("");
    if (turn !== app.state.turn) return;
    for (const m of moved) {
      if (m.type === "folder") rekey(m.from, m.path);
      host.moved?.(m.from, m.path);
    }
    const now = host.current();
    const hit = moved.find((m) => now && within(now, m.from));
    if (hit) host.open(hit.path + now.slice(hit.from.length));
    else if (now && gone.some((g) => within(now, g))) host.closed();
    paint();
    app.treeChanged?.("wiki");   // other windows read the tree again
  }

  const itemsBody = async (api, items) => Promise.all(items.map(async (i) => ({ path: i.path, type: i.type,
    ...(i.type === "page" ? { sha: await pageSha(api, i.path) } : {}) })));

  async function flushAll(turn, items) {
    for (const item of items) {
      if (turn !== app.state.turn) return false;
      if (host.flushUnder && !(await host.flushUnder(item.path))) {
        toast("저장하지 못한 글이 있어 옮기지 않았습니다.");
        return false;
      }
    }
    return true;
  }

  const said = (failed) => failed.length > 0 && toast(`${num(failed.length)}개는 하지 못했습니다: ${failed[0].error}`, { ms: 7000 });

  async function moveMany(items, to) {
    const m = model();
    items = items.filter((i) => verdict(i, to, m).ok);
    if (!items.length) { toast("그 위치로는 옮길 수 없습니다."); return false; }
    const { turn, api } = treeAction();
    if (!(await flushAll(turn, items))) return false;
    try {
      const done = await api("/tree/move-many", "POST", { items: await itemsBody(api, items), to, links: true });
      sel.clear();
      paintBar();
      await afterMany(turn, done.moved);
      said(done.failed);
      if (done.moved.length) {
        const where = to ? folderName(to) : "위키 맨 위";
        undoToast(turn, `${num(done.moved.length)}개를 ${where}${toParticle(where)} 옮겼습니다`, async () => {
          const back = new Map();
          for (const mv of done.moved) back.set(dirOf(mv.from), [...(back.get(dirOf(mv.from)) || []), { path: mv.path, type: mv.type }]);
          try {
            for (const [dir, list] of back) {
              const undone = await api("/tree/move-many", "POST", { items: list, to: dir, links: true });
              await afterMany(turn, undone.moved);
              if (undone.failed.length) { said(undone.failed); return; }
            }
            toast("되돌렸습니다");
          } catch (error) { say(error); }
        });
      }
      return true;
    } catch (error) {
      say(error);
      host.reload();
      return false;
    }
  }

  function deleteMany(items) {
    deleteItems(items, "");
  }

  async function pinMany(items) {
    const { turn, api } = treeAction();
    const pages = items.filter((i) => i.type === "page");
    if (!pages.length) return;
    const current = host.data().pinned || [];
    const on = !pages.every((i) => current.includes(i.path));
    try {
      for (const i of pages) {
        const done = await api("/pin", "POST", { path: i.path, pinned: on });
        host.data().pinned = done.pinned || [];
      }
      paint();
      undoToast(turn, `${num(pages.length)}개를 ${on ? "고정했습니다" : "고정에서 풀었습니다"}`, async () => {
        try {
          for (const i of pages) host.data().pinned = (await api("/pin", "POST", { path: i.path, pinned: !on })).pinned || [];
          paint();
        } catch (error) { say(error); }
      });
    } catch (error) { say(error); }
  }

  function moveManyDialog(items) {
    const turn = app.state.turn;
    const m = model();
    items = items.filter((i) => !(i.type === "page" && i.built));
    if (!items.length) return;
    const top = items.every((i) => i.type === "folder");
    const options = folderList(m, { people: true }).filter((f) => items.some((i) => verdict(i, f.path, m).ok));
    if (top && items.some((i) => verdict(i, "", m).ok)) options.unshift({ path: "", depth: 0 });
    if (!options.length) { toast("옮길 수 있는 폴더가 없습니다."); return; }
    const select = h("select", { class: "input", "aria-label": "옮길 폴더" },
      options.map((o) => h("option", { value: o.path }, `${"　".repeat(o.depth)}${o.path ? folderName(o.path) : "위키 맨 위"}`)));
    const ok = h("button", { type: "submit", class: "btn primary" }, "옮기기");
    const dialog = openDialog({
      title: "옮기기",
      body: [h("p", null, `선택한 ${num(items.length)}개를 옮길 폴더를 고르세요. 링크도 함께 고칩니다.`), select],
      footer: [btn("취소", () => dialog.close()), ok],
      onSubmit: () => { busy(ok, () => turn === app.state.turn && moveMany(items, select.value)).then(dialog.close, dialog.setError); },
    });
  }

  function bulkItems(items) {
    return [
      { label: `${num(items.length)}개 옮기기…`, icon: "move", onSelect: () => moveManyDialog(items) },
      { label: "잘라내기", icon: "move", hint: "Ctrl+X", onSelect: () => { clip = items; toast(`${num(items.length)}개를 잘라냈습니다. 놓을 폴더에서 Ctrl+V 를 누르세요.`); } },
      items.some((i) => i.type === "page") && { label: "고정 / 고정 해제", icon: "pin", onSelect: () => pinMany(items) },
      { label: "고른 노트로 마인드맵 만들기", icon: "mindmap", onSelect: () => mindmapOf(items) },
      "sep", { label: "선택 끝내기", icon: "x", onSelect: () => endPick() },
      "sep", { label: `${num(items.length)}개 삭제`, icon: "trash", danger: true, hint: "Delete", onSelect: () => deleteMany(items) },
    ];
  }

  // 고른 노트로 마인드맵 만들기: the picked notes, and the notes below the picked folders
  function mindmapOf(items) {
    const pages = host.data().pages || [];
    const paths = [...new Set(items.flatMap((i) => (i.type === "page" ? [i.path] : pages.filter((p) => p.path.startsWith(`${i.path}/`) && p.kind !== "index").map((p) => p.path))))].slice(0, 200);
    if (paths.length) host.mindmap({ type: "notes", paths }, { what: `노트 ${num(paths.length)}개` });
  }

  function pasteInto(row) {
    if (!clip.length) return;
    const to = row.type === "folder" ? row.path : dirOf(row.p.path);
    const items = clip;
    clip = [];
    moveMany(items, to);
  }

  // The bar above the list (wiki.js puts it under the 노트·폴더 buttons): pick, sort, open and close all, AI.
  const tool = (glyph, label, onclick) => h("button", { type: "button", class: "btn quiet small iconbtn", "aria-label": label,
    "data-tip": label, onclick }, icon(glyph));
  const count = h("span", { class: "wk-pickcount", role: "status" });
  const pickBar = h("div", { class: "wk-pickbar", role: "toolbar", "aria-label": "선택한 항목", hidden: true }, count,
    btn("이동…", () => moveManyDialog(picked()), { kind: "quiet small", glyph: "move" }),
    btn("고정", () => pinMany(picked()), { kind: "quiet small", glyph: "pin" }),
    btn("삭제", () => deleteMany(picked()), { kind: "quiet small", glyph: "trash" }),
    tool("x", "선택 끝내기", () => endPick()));
  const selectButton = tool("list-check", "여러 개 선택", () => { selecting = !selecting; if (!selecting) sel.clear(); paintBar(); paint(); });
  // The listing read again by hand (a change elsewhere that this window has not heard of).
  const reloadButton = tool("sync", "목록 새로 고치기", async () => { await host.reload(); paint(); });
  selectButton.setAttribute("aria-pressed", "false");
  const sortButton = tool("list", "정렬", () => openMenu(sortButton, [
    { label: "이름 순", radio: true, checked: sortMode === "name", onSelect: () => setSortMode("name") },
    { label: "최근 수정 순", radio: true, checked: sortMode === "recent", onSelect: () => setSortMode("recent") },
  ]));
  sortButton.setAttribute("aria-haspopup", "menu");
  const organizeButton = tool("spark", "정리", () => ao.menu("wiki", organizeButton));  // the 정리 menu holds the old 'AI로 정리하기' too
  const org = ao.attach(app, "wiki", { button: organizeButton, selected: () => picked().filter((i) => i.type === "page").map((i) => i.path),
    refresh: async () => { await host.reload(); paint(); }, empty: () => ![...model().known].some((f) => !model().system.has(f)),
    legacy: { label: "AI로 정리하기 (직접 고르기)", run: () => organize() } });
  const mindmapButton = tool("mindmap", "위키 전체로 마인드맵 만들기", () => host.mindmap({ type: "wiki" },
    { what: `위키 전체 (노트 ${num((host.data()?.pages || []).filter((p) => p.kind !== "index").length)}개)`, title: "" }));
  const bar = h("div", { class: "wk-tbar" }, h("div", { class: "wk-tools" }, fold.bar(), selectButton, organizeButton, mindmapButton, sortButton, reloadButton), org.slot, pickBar);

  function paintBar() {
    count.textContent = sel.size ? `${num(sel.size)}개 선택됨` : "고를 항목을 누르세요";
    pickBar.hidden = !sel.size && !selecting;
    selectButton.setAttribute("aria-pressed", String(selecting));
    for (const b of pickBar.querySelectorAll("button.btn:not(.iconbtn)")) b.disabled = !sel.size;
  }

  function organizeHow() {
    return {
      noun: "노트",
      target: "organize:wiki",
      view: "wiki",
      intro: "연결된 모델에 노트의 제목과 폴더 경로만 보냅니다(최근 200개까지). 노트 본문은 보내지 않습니다.",
      start: () => treeAction().api("/organize", "POST", { background: true }),
      // what the proposal saw of each note: the server moves it only if it is still so (not changed, moved or open)
      entry: (item) => ({ id: item.id, sha: item.sha ?? null, first: item.first ?? null }),
      apply: async (plan) => {
        const { turn, api } = treeAction();
        const items = plan.flatMap((g) => g.chats.map((c) => ({ path: c.id || c, type: "page" })));
        if (!(await flushAll(turn, items))) throw new Error("저장하지 못한 글이 있어 옮기지 않았습니다.");
        const done = await api("/organize/apply", "POST", { folders: plan });
        await afterMany(turn, done.moved.map((m) => ({ from: m.from, path: m.path, type: "page" })));
        said(done.failed);
        return done;
      },
      count: (done) => done.moved.length,
      undo: async (done) => {
        const { turn, api } = treeAction();
        try {
          const back = new Map();
          for (const mv of done.moved) back.set(mv.folder, [...(back.get(mv.folder) || []), { path: mv.path, type: "page" }]);
          for (const [dir, list] of back) {
            const undone = await api("/tree/move-many", "POST", { items: list, to: dir, links: true });
            await afterMany(turn, undone.moved);
            if (undone.failed.length) { said(undone.failed); return; }
          }
          // A new note could have arrived in this folder since the original move.
          const cleanup = done.created.length && await api("/tree/delete-many", "POST", {
            items: done.created.map((path) => ({ path, type: "folder" })), empty_only: true });
          await host.reload();
          paint();
          if (cleanup && cleanup.failed.length) said(cleanup.failed);
          else toast("정리하기 전으로 되돌렸습니다.");
        } catch (error) { say(error); }
      },
    };
  }

  // "AI로 정리하기": the model sees titles and folder paths only (the server builds that); the review dialog is explorer's.
  function organize() {
    openOrganize(app, organizeHow());
  }
  registerOrganize(app, organizeHow());   // a proposal that arrives later (or after a reload) opens with it


  // --- wiring -------------------------------------------------------------------------------------

  ao.decorate("wiki", el, () => [...el.querySelectorAll(".wk-trow")].flatMap((node) => {
    const row = rowOf.get(node);
    if (!row || row.type === "trash" || row.system || (row.type === "page" && row.p.kind === "index")) return [];
    return [{ row: node, kind: row.type === "folder" ? "folder" : "item", id: row.type === "folder" ? row.path : row.p.path, at: node.querySelector(".wk-more") }];
  }));
  el.addEventListener("keydown", onKey);
  el.addEventListener("keydown", onUndoKey);
  el.addEventListener("click", onClick);
  bz.liveTips(el, (node) => {  // the elapsed time in the tip is current when it is read
    const row = rowOf.get(node);
    const job = row?.type === "page" ? (host.aiJobs?.() || []).find((j) => j.path === row.p.path) : null;
    return row?.type === "page" ? busymodel.wikiMark(job?.state || host.aiAt?.(row.p.path), job?.since, Date.now()).tip : null;
  });
  el.addEventListener("contextmenu", onContext);
  el.addEventListener("focusin", (e) => {
    const node = e.target.closest?.(".wk-trow");
    if (node && node.getAttribute("tabindex") !== "0") rove(node);
  });
  el.addEventListener("pointerdown", (e) => {
    clearTimeout(press?.timer);
    press = null;
    swallow = false;
    const node = e.target.closest?.(".wk-trow");
    if (e.pointerType !== "touch" || !node || !rowOf.get(node) || e.target.closest(".wk-more")) return;
    const at = { x: e.clientX, y: e.clientY };
    press = { ...at, timer: setTimeout(() => { press = null; swallow = true; navigator.vibrate?.(10); menu(node, at); }, 500) };
  });
  el.addEventListener("pointermove", (e) => { if (press && Math.hypot(e.clientX - press.x, e.clientY - press.y) > 10) { clearTimeout(press.timer); press = null; } });
  for (const name of ["pointerup", "pointercancel"]) el.addEventListener(name, () => { clearTimeout(press?.timer); press = null; });
  el.addEventListener("dragstart", onDragStart);
  el.addEventListener("dragover", onDragOver);
  el.addEventListener("dragleave", (e) => { if (!el.contains(e.relatedTarget)) { stopHover(); outline(null); } });
  el.addEventListener("drop", onDrop);
  el.addEventListener("dragend", onDragEnd);

  return {
    el, bound, bar, pager, windowOf, paint, reveal, newNote, noteFolders, newFolder, uploadHtml, openTrash,
    refreshNoteFolders: () => refreshLocation?.(),
    // Page actions are also available when the tree is hidden (mobile or a search result).
    deletePage: (p) => {
      if (p.kind !== "index" && p.path === host.current()) deleteItems([itemOf({ type: "page", p })]);
    },
    renamePage: (p) => rename({ type: "page", p }),
    convertPage: (p) => convertDialog({ type: "page", path: p.path, title: p.title, built: !!p.built, p }),
    selected: () => selected,
    clearFolder: () => { selected = null; },
    reset: () => {
      refreshLocation = null;
      for (const node of document.querySelectorAll("#toasts .wk-undo")) node.remove();
      undoing = null; clip = []; dragMany = [];
      start = 0; group = seek = ""; pager.hidden = true; selected = null; sel.clear(); selecting = false; paintBar();
      rowFocus = ""; wanted = null; drag = null; stopHover(); fill(el); boundFor = ""; bound.hidden = true; fill(bound);
    },
    // Opens the folder of a page and marks it, so that the row is seen when the page is chosen elsewhere.
    follow: (path) => { seek = `p:${path}`; selected = null; if (dirOf(path)) fold.open(dirOf(path), { quiet: true }); },
  };
}
