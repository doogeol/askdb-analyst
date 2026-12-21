// Local navigation. Only search the current project's list and the visible parts of the app.
// Never read form values, prompts or connection details to build the index.
import { h, fill, icon, openDialog } from "./ui.js";

const GLYPHS = { ask: "chat", dash: "dash", calendar: "calendar", stickies: "stickies", sources: "src", agent: "agent", wiki: "book", settings: "gear",
  hub: "hub", stats: "bars", review: "check", sql: "code", files: "folder", diff: "diff", evals: "gauge" };
const clean = (s) => s.normalize("NFC").toLowerCase().replace(/\s+/g, "");

function destinations(app, views, settings) {
  const { id, cid, chats, hub } = app.state;
  const folders = new Map((chats?.nodes || []).filter((n) => n.type === "folder").map((n) => [n.id, n.title]));
  const recent = (chats?.nodes || []).filter((n) => n.type === "chat")
    .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")))
    .map((n) => ({ title: n.title || "제목 없는 대화", group: folders.get(n.parent) || "대화", glyph: n.pinned ? "pin" : "chat",
      words: "대화", open: () => app.openChat(n.id) }));
  // Follow the actual navigation, including any hidden entries; tools without an icon follow their owners.
  const order = [...document.querySelectorAll("#tabs a[data-view]")].map((link) => link.dataset.view);
  const screens = [...order, ...Object.keys(views).filter((id) => !order.includes(id))]
    .map((id) => [id, views[id]]).filter(([view]) => {
    if (view === "hub") return hub;
    if (view === "wiki") return app.FEATURES.wiki;
    if (view === "evals") return app.FEATURES.evals && app.advanced();
    return view !== "sql" || app.advanced();
  }).map(([view, title]) => ({ title, group: "화면", glyph: GLYPHS[view],
    open: () => app.go(view, id, view === "ask" ? cid : null) }));
  return [{ title: "새 대화", group: "대화", glyph: "edit", open: () => app.newChat() },
    ...recent.slice(0, 4), ...screens, ...settings, ...recent.slice(4)];
}

// Korean filenames and titles may use decomposed syllables on macOS. Match with either spacing.
// Exact names precede prefixes, then substrings and finally the words in a setting's description.
export function matches(list, query) {
  const key = clean(query);
  if (!key) return list;
  const groups = [[], [], [], []];
  for (const item of list) {
    const name = clean(item.title);
    if (name === key) groups[0].push(item);
    else if (name.startsWith(key)) groups[1].push(item);
    else if (name.includes(key)) groups[2].push(item);
    else if (clean(item.group + item.title + (item.words || "")).includes(key)) groups[3].push(item);
  }
  return groups.flat();
}

export function quickJump(app, views, settings, settingsOnly) {
  const project = app.state.id;
  const all = settingsOnly ? settings : destinations(app, views, settings);
  const placeholder = settingsOnly ? "테마, 모델, 백업 등으로 찾기" : "화면, 설정, 대화 제목 찾기";
  const input = h("input", { type: "search", role: "combobox", "aria-autocomplete": "list", "aria-expanded": "true",
    "aria-controls": "quick-results", "aria-label": placeholder, placeholder, maxlength: 100, enterkeyhint: "go",
    autocomplete: "off", autofocus: true, spellcheck: "false", "data-key": "quick-input" });
  const list = h("div", { id: "quick-results", role: "listbox", "aria-label": "이동할 곳" });
  const message = h("p", { class: "quick-message", role: "status" });
  let items = [], at = -1, picked = null;
  function select(index) {
    if (!items.length) return;
    list.children[at]?.setAttribute("aria-selected", "false");
    at = (index + items.length) % items.length;
    const row = list.children[at];
    row.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", row.id);
    row.scrollIntoView({ block: "nearest" });
  }
  function choose(item) {
    if (!item) return;
    picked = item;
    dialog.close();
  }
  function render() {
    const found = matches(all, input.value);
    items = found.slice(0, 80);
    at = -1;
    input.removeAttribute("aria-activedescendant");
    fill(list, items.map((item, i) =>
      h("div", { id: "quick-option-" + i, role: "option", "aria-selected": "false", title: item.title,
        onmousedown: (e) => e.preventDefault(), onclick: () => choose(item) },
      icon(item.glyph), h("span", { class: "quick-name" }, item.title),
      h("span", { class: "quick-kind", title: item.group }, item.group), icon("right", "s14"))));
    message.textContent = !found.length ? "일치하는 항목이 없습니다. 다른 이름으로 찾아보세요."
      : found.length > items.length ? found.length + "개 중 처음 80개를 표시합니다. 검색어를 더 입력해 보세요." : "";
    list.scrollTop = 0;
    select(0);
  }
  input.addEventListener("input", render);
  input.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter") { e.preventDefault(); choose(items[at]); }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      select(at + (e.key === "ArrowDown" ? 1 : -1));
    }
  });
  const dialog = openDialog({ title: settingsOnly ? "설정 찾기" : "빠른 이동", cls: "quick-jump",
    body: [h("div", { class: "search" }, icon("search"), input), list, message],
    footer: h("span", { class: "help" }, "↑ ↓ 선택　 Enter 열기　 Esc 닫기"),
    // Complete the dialog's focus restoration before a destination takes the keyboard.
    onClose: () => { if (picked) queueMicrotask(() => {
      if (app.state.id === project && !app.state.ended) picked.open();
    }); } });
  dialog.body.removeAttribute("tabindex");
  render();
}
