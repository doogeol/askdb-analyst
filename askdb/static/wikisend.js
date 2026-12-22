// 위키에 보내기: one place for an answer or a deep research report that is saved as a wiki note at once.
// The server writes the final page and answers {path, title, folder, kind, cut, already}; only after that
// reply does the entry carry `wiki_sent` here (nothing is marked before). Used by ask.js and research.js.
import { h, btn, busy, openDialog, toast, num } from "./ui.js";

let app;
const inflight = new Set();  // entry ids with a request on the way: one press at a time
const chips = new Map();     // entry id -> the buttons drawn for it, repainted when the state changes

export function init(given) {
  app = given;
}

// "saved" once the server made a note, "failed" when an automatic save did not, else "none".
export function stateOf(entry) {
  if (entry?.wiki_sent?.path) return "saved";
  if (entry?.wiki_sent_error) return "failed";
  return "none";
}

export const LABELS = { saved: "위키에 저장됨 · 열기", failed: "위키 저장 실패 · 다시 시도" };

export function openNote(path) {
  app.go("wiki", app.state.id, { rest: String(path).split("/") });
}

async function openSaved(entry, url) {
  const turn = app.state.turn;
  try {
    const { found } = await app.api(url, "POST", { lookup_only: true });
    if (turn !== app.state.turn) return;
    if (!found) {
      toast("저장한 노트를 찾을 수 없습니다. 휴지통을 확인하거나 다시 저장하세요.");
      return;
    }
    entry.wiki_sent = { ...entry.wiki_sent, ...found };
    repaint(entry);
    openNote(found.path);
  } catch (error) {
    if (turn === app.state.turn) toast(error.message || "저장한 노트를 열지 못했습니다.");
  }
}

function settled(entry, made) {
  entry.wiki_sent = { path: made.path, title: made.title, at: new Date().toISOString() };
  delete entry.wiki_sent_error;
  repaint(entry);
  app.wikiChanged?.();
}

// url: the route that makes the note (…/wiki-note of a chat entry, …/research/<id>/wiki of a report).
// options: {folder, again}. Resolves to the server's reply, or null when it failed (the toast says why).
export async function send(entry, url, options = {}) {
  if (inflight.has(entry.id)) return null;
  inflight.add(entry.id);
  const turn = app.state.turn;
  const body = {};
  if (options.folder) body.folder = options.folder;
  if (options.template) body.writing_style = options.template;
  if (options.again) body.again = true;
  let made;
  try {
    made = await app.api(url, "POST", body);
  } catch (error) {
    if (turn === app.state.turn) toast(error.message || "위키에 저장하지 못했습니다", { ms: 8000,
      action: { label: "다시 시도", onclick: () => turn === app.state.turn && send(entry, url, options) } });
    return null;
  } finally {
    inflight.delete(entry.id);
  }
  if (turn !== app.state.turn) return made;
  const open = { label: "열기", onclick: () => turn === app.state.turn && openSaved(entry, url) };
  if (made.already) {
    entry.wiki_sent = { ...entry.wiki_sent, path: made.path, title: made.title };
    repaint(entry);
    toast("이미 위키에 저장한 답입니다", { action: open });
    return made;
  }
  settled(entry, made);
  if (made.style_notice) toast(made.style_notice);
  const cut = made.cut ? ` · 노트 크기 한도를 넘어 뒷부분 ${num(made.cut.left)}자는 넣지 않았습니다` : "";
  toast(`위키에 저장했습니다 · ${made.title}${cut}`, { action: open, ms: made.cut ? 12000 : 8000 });
  return made;
}

// Saved: opens the note. Failed: tries again. Nothing yet: `idle` (a label) sends, or null draws no button.
// `again: true` draws the quiet 다시 저장 button instead: shown only once saved, it makes a new note.
export function button(entry, url, { idle = null, key, kind = "small", again = false } = {}) {
  const node = h("button", { type: "button", class: `btn ${kind}`, "data-key": key || null });
  if (again) node.dataset.role = "again";
  node.addEventListener("click", () => {
    const state = stateOf(entry);
    if (again) busy(node, () => send(entry, url, { again: true }));
    else if (state === "saved") busy(node, () => openSaved(entry, url));
    else busy(node, () => send(entry, url));
  });
  node.dataset.idle = idle || "";
  if (!chips.has(entry.id)) chips.set(entry.id, new Set());
  chips.get(entry.id).add(node);
  paint(node, entry);
  return node;
}

// The buttons of this entry still on the page are drawn anew; those a redraw left behind are forgotten.
function repaint(entry) {
  const drawn = chips.get(entry.id) || new Set();
  for (const node of drawn) {
    if (node.isConnected) paint(node, entry);
    else drawn.delete(node);
  }
}

function paint(node, entry) {
  const state = stateOf(entry);
  const idle = node.dataset.idle;
  node.dataset.state = state;
  if (node.dataset.role === "again") {
    node.hidden = state !== "saved";
    node.replaceChildren("다시 저장");
    return;
  }
  node.hidden = state === "none" && !idle;
  node.replaceChildren(state === "none" ? idle : LABELS[state]);
  node.title = state === "saved" ? entry.wiki_sent.path : "";
}

// The export menu's rows: 보내기 (or 열기 + 다시 저장 once sent) and the one with a folder to choose.
export function menuItems(entry, url, project) {
  const sent = stateOf(entry) === "saved";
  return [
    sent
      ? { label: "위키에서 열기", icon: "book", onSelect: () => openSaved(entry, url) }
      : { label: "위키에 보내기", icon: "book", onSelect: () => send(entry, url) },
    sent && { label: "다시 저장 (새 노트)", icon: "book", onSelect: () => send(entry, url, { again: true }) },
    { label: "위키에 보내기 (폴더 고르기)…", icon: "book", onSelect: () => chooseFolder(entry, url, project) },
  ].filter(Boolean);
}

async function chooseFolder(entry, url, project) {
  const base = app.base(project);
  const kind = entry.research ? "research" : "answer";
  const [settings, wiki, writing] = await Promise.all([
    app.api(`${base}/wiki/send-settings`).catch(() => null),
    app.api(`${base}/wiki`).catch(() => null),
    app.api(`${base}/writing`, "POST", {}).catch(() => null),
  ]);
  const pick = h("select", { id: "ws-writing", "data-key": "ws-writing" },
    h("option", { value: "" }, "답변 양식 유지"),
    (writing?.templates || []).map((item) => h("option", { value: item.id }, item.name)));
  const remembered = settings?.folders?.[kind] || "";
  const paths = (wiki?.folders || []).filter((f) => !f.system).map((f) => f.path);
  for (const path of [remembered, settings?.folders?.answer, settings?.folders?.research]) {
    if (path && !paths.includes(path)) paths.push(path);
  }
  const select = h("select", { id: "ws-folder", name: "folder", "data-key": "wiki-send-folder" },
    paths.map((path) => h("option", { value: path, selected: path === remembered || null }, path)));
  const ok = h("button", { type: "submit", class: "btn primary" }, "저장");
  const dialog = openDialog({
    title: "위키에 보내기",
    body: h("div", { class: "field" }, h("label", { for: "ws-folder" }, "저장할 폴더"), select,
      h("label", { for: "ws-writing" }, "노트 양식"), pick,
      h("p", { class: "help" }, "원문은 유지하고 제목 번호와 노트 기본 양식을 적용합니다.")),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      dialog.close();
      await send(entry, url, { template: pick.value || undefined, folder: select.value || undefined, again: stateOf(entry) === "saved" || undefined });
    }),
  });
}
