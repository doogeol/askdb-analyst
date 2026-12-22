// 범위 설정 (design note chat §3.3): the scope of a conversation is a choice of notes and folders (and, when asked
// for, linked notes and registered data). The dialog is the 질문 범위 dialog of ask.js with a tree of the wiki in it:
// the same shell, footer, search box, row classes and keys; it defines no dialog of its own.
import { h, icon, fill, btn, busy, openDialog, scopeList, searchBox, switchControl, num } from "./ui.js";
import { attach } from "./treefold.js";

export const PRESETS = [["note", "이 노트만"], ["folder", "이 폴더"], ["tree", "이 폴더와 하위"], ["wiki", "프로젝트 전체"],
  ["custom", "직접 선택…"]];
export const MAX_NOTES = 200, MAX_FOLDERS = 50;
const WAIT = 300;   // ms the footer count waits for the last tick

const dirOf = (path) => (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "");
const baseOf = (path) => path.slice(path.lastIndexOf("/") + 1);
const ko = (a, b) => a.localeCompare(b, "ko");

// The scope a preset means for this anchor note (what the server's `preset()` makes). `keep`: linked and data stay.
export function presetScope(name, anchor, keep = {}) {
  const rest = { linked: !!keep.linked && !!anchor, data: keep.data ?? false };
  if (anchor && name === "note") return { preset: "note", notes: [anchor], folders: [], ...rest };
  if (anchor && name === "folder") return { preset: "folder", notes: [], folders: [{ path: dirOf(anchor), deep: false }], ...rest };
  if (anchor && name === "tree") return { preset: "tree", notes: [], folders: [{ path: dirOf(anchor), deep: true }], ...rest };
  return { preset: "wiki", notes: [], folders: [{ path: "", deep: true }], ...rest };
}

// What the stored scope of a conversation shows as its preset (a conversation with none: 이 노트만).
export const presetOf = (scope, anchor) => (scope?.preset && PRESETS.some(([id]) => id === scope.preset) ? scope.preset
  : anchor ? "note" : "wiki");

export const presetName = (id) => PRESETS.find(([key]) => key === id)?.[1] || "";

export const saveScope = (app, cid, scope, project = app.state.id) => app.api(`${app.base(project)}/note-chats/${encodeURIComponent(cid)}/scope`, "PUT", { scope });
export const summaryOf = (app, scope, path) => app.api(`${app.base()}/note-chats/scope/summary`, "POST", { scope, path: path || null });
export { saveScope as save };

// The summary line as nodes: `노트 3 · 폴더 2 · 약 41쪽 · 보내는 자료 보기`. Nothing cut or gone is left unsaid.
// `lead`: a first part (이 노트 · 저장 안 된 글 포함). `preview`: the 보내는 자료 보기 button's action.
// `dismiss`: what 확인 does for the notice of items that were taken out of the scope.
export function summaryLine(summary, { lead = "", preview = null, dismiss = null, key = "ns" } = {}) {
  const parts = [];
  const text = (value, cls = "") => h("span", { class: `ns-part ${cls}`.trim() }, value);
  if (lead) parts.push(text(lead, "ns-lead"));
  if (summary) {
    const s = summary;
    const counts = [s.notes ? `노트 ${num(s.notes)}` : "", s.folders ? `폴더 ${num(s.folders)}` : ""].filter(Boolean);
    if (counts.length) parts.push(text(counts.join(" · ")));
    else if (!s.linked && !s.data && !lead) parts.push(text("범위가 비어 있습니다"));
    if (s.approx_pages) parts.push(text(`약 ${num(s.approx_pages)}쪽`));
    if (typeof s.linked === "number" && s.linked > 0) parts.push(text(`+ 연결된 노트 ${num(s.linked)}`));
    else if (s.linked) parts.push(text("+ 연결된 노트"));
    if (s.data) parts.push(text("+ 데이터"));
    if (s.notices?.length) {
      const cut = text("일부만 보냄", "ns-warn");
      cut.setAttribute("title", s.notices.join("\n"));
      parts.push(cut);
    }
    if (s.folders && s.indexed === false) parts.push(text("검색 색인 없음", "ns-warn"));
    if (s.missing?.length) parts.push(text(`찾을 수 없는 항목 ${num(s.missing.length)}개`, "ns-warn"));
    if (s.dropped?.length) {
      const gone = text(`삭제된 항목 ${num(s.dropped.length)}개 빠짐`, "ns-warn");
      gone.setAttribute("title", s.dropped.map((d) => d.path).join("\n"));
      if (dismiss) {
        gone.append(" ", h("button", { type: "button", class: "ns-link", "data-key": `${key}-dismiss`,
          "aria-label": "삭제된 항목 알림 확인", onclick: () => dismiss() }, "확인"));
      }
      parts.push(gone);
    }
  }
  if (preview) {
    parts.push(h("span", { class: "ns-part" }, h("button", { type: "button", class: "ns-link", "data-key": `${key}-preview`,
      onclick: (e) => preview(e.currentTarget) }, "보내는 자료 보기")));
  }
  return parts.flatMap((part, i) => (i ? [" · ", part] : [part]));
}

// --- the picker -----------------------------------------------------------------------------------------------------

// What the wiki lists: folders (with their parents) and notes; an index or a page that is switched off is no source.
function treeOf(listing) {
  const folders = new Set();
  const addFolder = (path) => { for (let at = path; at; at = dirOf(at)) folders.add(at); };
  const pages = (listing?.pages || []).filter((p) => p.kind !== "index" && p.status !== "rejected");
  const used = new Set(pages.map((p) => p.folder || ""));
  for (const f of listing?.folders || []) if (f.path && (!f.system || used.has(f.path))) addFolder(f.path);   // an empty generated folder is no choice
  for (const p of pages) addFolder(p.folder || "");
  const kids = new Map(), notes = new Map();
  for (const path of [...folders].sort((a, b) => ko(baseOf(a), baseOf(b)))) {
    const parent = dirOf(path);
    kids.set(parent, [...(kids.get(parent) || []), path]);
  }
  for (const p of [...pages].sort((a, b) => ko(a.title || a.path, b.title || b.path))) {
    const parent = p.folder || "";
    notes.set(parent, [...(notes.get(parent) || []), p]);
  }
  const system = new Set((listing?.folders || []).filter((f) => f.system).map((f) => f.path));
  return { folders, kids, notes, pages, system };
}

export function open({ app, cid = null, anchor = null, scope = null, listing = null, onApply = null }) {
  const start = scope || presetScope(anchor ? "note" : "wiki", anchor);
  const pick = { notes: new Set(start.notes || []), folders: new Map((start.folders || []).map((f) => [f.path, !!f.deep])),
    linked: !!start.linked && !!anchor, data: start.data ?? false };
  let model = treeOf(null);
  let term = "";
  let turn = 0, timer = 0, closed = false;

  const count = h("span", { class: "scope-count", role: "status" }, "범위를 불러오는 중");
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "ns-apply" }, "적용");
  const treeBox = h("div", { class: "ns-tree", role: "presentation" });
  const rootInput = h("input", { type: "checkbox", "data-key": "ns-root" });
  const rootRow = h("label", { class: "check ns-all" }, rootInput, h("span", null, "프로젝트 전체"));
  const linkedInput = h("input", { type: "checkbox", "data-key": "ns-linked" });
  const linkedCount = h("span", { class: "ns-n" });
  const linkedBlock = anchor ? h("div", { class: "ns-linked" }, h("div", { class: "scope-head" }, "이 노트에서"),
    h("label", { class: "check scope-d0" }, linkedInput, h("span", null, "연결된 노트"), linkedCount)) : null;
  const dataList = h("div", { class: "ns-datalist", hidden: true });
  const dataSwitch = switchControl({ label: "등록한 자료도 찾아보기", checked: !!pick.data, key: "ns-data",
    onchange: (on) => { pick.data = on ? (pick.ids?.length ? pick.ids : true) : false; dataList.hidden = !on; recount(); } });
  const dataBlock = h("div", { class: "ns-data", hidden: true }, h("div", { class: "scope-head" }, "데이터"), dataSwitch, dataList);
  const wikiHead = h("div", { class: "scope-head" }, "위키");
  const empty = h("p", { class: "help ns-empty", hidden: true }, "찾는 노트나 폴더가 없습니다.");
  const list = h("div", { class: "scope-list ns-list", role: "group", "aria-label": "범위", "data-scroll": "ns-list" },
    rootRow, wikiHead, treeBox, empty, linkedBlock, dataBlock);
  const find = searchBox({ label: "범위 이름으로 찾기", placeholder: "이름으로 찾기", key: "ns-search",
    oninput: (value) => { term = value.trim().toLowerCase(); paintTree(); } });
  find.input.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });

  // --- fold (treefold.js): a folder's id is its path, a note's `p:` and its path ---
  const nodes = () => [...[...model.folders].map((path) => ({ id: path, parent: dirOf(path) || null, folder: true })),
    ...model.pages.map((p) => ({ id: `p:${p.path}`, parent: p.folder || null, folder: false }))];
  const fold = attach(treeBox, {
    key: "scope-wiki", project: () => app.state.id, prefs: { get: app.pref, set: app.setPref }, nodes,
    rowSelector: ".ns-row", getId: (row) => row.getAttribute("data-id"), getLevel: (row) => Number(row.getAttribute("aria-level")),
    isFolder: (row) => row.getAttribute("data-kind") === "folder", chevron: ".ns-chev", label: ".ns-name",
    active: () => (anchor ? `p:${anchor}` : null), rowToggles: () => true, onChange: () => paintTree(),
  });
  list.addEventListener("keydown", (e) => {   // the arrows of the tree: → opens a folder, ← closes it or goes up
    const box = e.target;
    if (!(box instanceof HTMLInputElement) || (e.key !== "ArrowRight" && e.key !== "ArrowLeft")) return;
    const row = box.closest(".ns-row");
    if (!row) return;
    const id = row.getAttribute("data-id");
    if (row.getAttribute("data-kind") === "folder" && (e.key === "ArrowRight") !== fold.isOpen(id)) { e.preventDefault(); fold.set(id, e.key === "ArrowRight"); return; }
    if (e.key === "ArrowLeft") {
      const parent = id.startsWith("p:") ? model.pages.find((p) => p.path === id.slice(2))?.folder : dirOf(id);
      if (parent) { e.preventDefault(); treeBox.querySelector(`.ns-row[data-id="${CSS.escape(parent)}"] input`)?.focus(); }
    }
  });

  // --- what a row says about the choice ---
  const under = (path, folder) => !folder ? true : path === folder || path.startsWith(`${folder}/`);
  // A note or folder is covered when a ticked folder reaches it (deep: all below; not deep: its own notes).
  function covered(path, isFolder) {
    for (const [folder, deep] of pick.folders) {
      if (deep && (folder === "" || (path !== folder && under(path, folder)))) return true;
      if (!deep && !isFolder && dirOf(path) === folder) return true;
    }
    return false;
  }

  function folderRow(path, level) {
    const own = pick.folders.has(path), cover = !own && covered(path, true);
    const input = h("input", { type: "checkbox", value: path, checked: own || cover, "data-key": `ns-f-${path}`,
      "aria-disabled": cover ? "true" : null });
    input.addEventListener("change", () => {
      if (cover) { input.checked = true; return; }
      if (input.checked) pick.folders.set(path, true); else pick.folders.delete(path);
      pick.preset = "custom";
      paintTree();
      recount();
    });
    const sub = own ? switchControl({ label: "하위 폴더 포함", checked: pick.folders.get(path), key: `ns-deep-${path}`,
      onchange: (on) => { pick.folders.set(path, on); paintTree(); recount(); } }) : null;
    sub?.classList.add("ns-sub");
    const open = fold.isOpen(path);
    const row = h("label", { class: `check scope-d${Math.min(level, 2)} ns-row${cover ? " ns-covered" : ""}`, "data-kind": "folder",
      "data-id": path, "aria-level": String(level + 1), "aria-expanded": String(open), title: path, "data-lvl": String(level) },
    h("i", { class: "ns-chev" }), input, icon(model.system.has(path) ? "book" : open ? "folder-open" : "folder", "kind-ico"),
    h("span", { class: "tk-word" }, "폴더 "), h("span", { class: "ns-name" }, baseOf(path)), sub);
    row.style.setProperty("--ns-lvl", String(level));
    return row;
  }

  function noteRow(p, level) {
    const own = pick.notes.has(p.path), cover = !own && covered(p.path, false);
    const input = h("input", { type: "checkbox", value: p.path, checked: own || cover, "data-key": `ns-n-${p.path}`,
      "aria-disabled": cover ? "true" : null });
    input.addEventListener("change", () => {
      if (cover) { input.checked = true; return; }
      if (input.checked) pick.notes.add(p.path); else pick.notes.delete(p.path);
      pick.preset = "custom";
      paintTree();
      recount();
    });
    const name = p.title || baseOf(p.path);
    const row = h("label", { class: `check scope-d${Math.min(level, 2)} ns-row${cover ? " ns-covered" : ""}`, "data-kind": "note",
      "data-id": `p:${p.path}`, "aria-level": String(level + 1), title: p.path, "data-lvl": String(level) },
    h("i", { class: "ns-chev ns-nochev" }), input, icon("doc", "kind-ico"), h("span", { class: "tk-word" }, "노트 "),
    h("span", { class: "ns-name" }, name));
    row.style.setProperty("--ns-lvl", String(level));
    return row;
  }

  function paintTree() {
    fold.sync();
    const hits = new Set();
    if (term) {
      for (const path of model.folders) if (baseOf(path).toLowerCase().includes(term)) hits.add(path);
      for (const p of model.pages) if (`${p.title || ""} ${baseOf(p.path)}`.toLowerCase().includes(term)) hits.add(`p:${p.path}`);
    }
    fold.setFilter(term ? hits : null);
    const shown = new Set();
    if (term) {
      for (const id of hits) {
        shown.add(id);
        const folder = id.startsWith("p:") ? model.pages.find((p) => `p:${p.path}` === id)?.folder || "" : dirOf(id);
        for (let at = folder; at; at = dirOf(at)) shown.add(at);
      }
    }
    const rows = [];
    const walk = (parent, level) => {
      for (const path of model.kids.get(parent) || []) {
        if (term && !shown.has(path)) continue;
        rows.push(folderRow(path, level));
        if (fold.isOpen(path)) walk(path, level + 1);
      }
      for (const p of model.notes.get(parent) || []) if (!term || shown.has(`p:${p.path}`)) rows.push(noteRow(p, level));
    };
    walk("", 0);
    rootInput.checked = pick.folders.get("") === true;
    fill(treeBox, rows);
    fold.refresh();
    const dataHidden = term && !"등록한 자료도 찾아보기 데이터".includes(term);
    empty.hidden = !term || rows.length > 0 || !dataHidden;
    wikiHead.hidden = !!term && rows.length === 0;
    if (linkedBlock) linkedBlock.hidden = !!term && !"연결된 노트 이 노트에서".includes(term);
    dataBlock.hidden = dataBlock.dataset.on !== "1" || dataHidden;
  }

  rootInput.addEventListener("change", () => {
    if (rootInput.checked) { pick.folders.clear(); pick.notes.clear(); pick.folders.set("", true); } else pick.folders.delete("");
    pick.preset = "custom";
    paintTree();
    recount();
  });
  linkedInput.addEventListener("change", () => { pick.linked = linkedInput.checked; pick.preset = "custom"; recount(); });
  linkedInput.checked = pick.linked;

  // --- the count of the footer (the server's, as the summary line of the composer) ---
  const built = () => ({ preset: pick.preset || start.preset || "custom", notes: [...pick.notes].sort(),
    folders: [...pick.folders].map(([path, deep]) => ({ path, deep })).sort((a, b) => ko(a.path, b.path)),
    linked: pick.linked && !!anchor, data: pick.data });
  const tooMany = () => pick.notes.size > MAX_NOTES ? `노트는 ${num(MAX_NOTES)}개까지 고를 수 있습니다.`
    : pick.folders.size > MAX_FOLDERS ? `폴더는 ${num(MAX_FOLDERS)}개까지 고를 수 있습니다.` : "";
  function recount() {
    const why = tooMany();
    ok.disabled = !!why;
    if (why) { count.textContent = why; return; }
    clearTimeout(timer);
    const mine = ++turn;
    timer = setTimeout(async () => {
      try {
        const s = await summaryOf(app, built(), anchor);
        if (mine !== turn || closed) return;
        const bits = [s.notes ? `노트 ${num(s.notes)}` : "", s.folders ? `폴더 ${num(s.folders)}` : "",
          s.approx_pages ? `약 ${num(s.approx_pages)}쪽` : "", s.data ? "데이터" : ""].filter(Boolean);
        count.textContent = bits.join(" · ") || "범위가 비어 있습니다";
        linkedCount.textContent = typeof s.linked === "number" ? ` (${num(s.linked)})` : "";
      } catch {
        if (mine === turn && !closed) count.textContent = `노트 ${num(pick.notes.size)} · 폴더 ${num(pick.folders.size)}`;
      }
    }, WAIT);
  }

  const dialog = openDialog({
    title: "대화 범위", wide: true, cls: "scope-dlg",
    body: [find, fold.bar(), list,
      h("p", { class: "help" }, "폴더는 통째로 보내지 않고, 질문에 맞는 부분만 찾아 보냅니다. 앞선 대화 내용은 그대로 전해집니다.")],
    footer: [count, btn("취소", () => dialog.close(), { attrs: { "data-key": "ns-cancel" } }), ok],
    onClose: () => { closed = true; clearTimeout(timer); },
    onSubmit: () => busy(ok, async () => {
      if (tooMany()) return;
      const next = built();
      try {
        if (onApply) await onApply(next);
        else if (cid && cid !== "new") await saveScope(app, cid, next);
      } catch (error) {
        dialog.setError(error);
        return;
      }
      dialog.close();
    }),
  });
  // Enter applies, the arrows move between the rows (Space toggles, as a checkbox does).
  dialog.body.addEventListener("keydown", (e) => {
    const box = e.target;
    if (!(box instanceof HTMLInputElement) || box.type !== "checkbox") return;
    if (e.key === "Enter") { e.preventDefault(); dialog.form.requestSubmit(); return; }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const boxes = [...dialog.body.querySelectorAll(".scope-list input[type=checkbox]")].filter((b) => !b.closest("[hidden]"));
    const next = boxes[boxes.indexOf(box) + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) { e.preventDefault(); next.focus(); }
  });
  recount();

  // The wiki's listing and the registered data come in after the dialog is open.
  (async () => {
    try {
      const given = typeof listing === "function" ? listing() : listing;
      const wiki = given || await app.api(`${app.base()}/wiki`);
      if (closed) return;
      model = treeOf(wiki);
    } catch (error) {
      if (!closed) dialog.setError(error);
    }
    fold.sync();
    for (const path of pick.folders.keys()) if (path) fold.reveal(path, { quiet: true, scroll: false });
    for (const path of pick.notes) fold.reveal(`p:${path}`, { quiet: true, scroll: false });
    paintTree();
    try {
      const found = await app.api(`${app.base()}/categories`);
      if (closed) return;
      const names = (found.names || []).filter((name) => name !== "wiki");
      if (names.length || (found.categories || []).length) {
        const ids = Array.isArray(pick.data) ? pick.data : [];
        pick.ids = ids;
        const picker = scopeList(found.categories || [], names, ids, { onchange: (picked) => {
          pick.ids = picked;
          if (dataSwitch.checked) pick.data = picked.length ? picked : true;
          recount();
        } });
        dataList.append(...picker.nodes[1].children);
        dataList.hidden = !pick.data;
        dataBlock.dataset.on = "1";
        paintTree();
      }
    } catch {
      // no data list: the notes are all there is to choose
    }
  })();
  return dialog;
}
