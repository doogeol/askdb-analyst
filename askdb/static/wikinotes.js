// "위키 문서 제안" under an answer (design chat wiki §3): what the model proposes to write, a preview of each,
// and the button that is the only way anything gets written. Names and text are the model's: they become text
// nodes (the body through markdown.js), and only the title and the folder can be changed here.
import { h, icon, fill, btn, num, summary, toast } from "./ui.js";
import { renderText } from "./markdown.js";
import { hooks as faithfulHooks } from "./wikiapps.js";

const AI = "아직 만들지 않았습니다. 초안으로 만들어지며, 조회 결과에서 온 값이 들어 있을 수 있습니다. 읽어 보고 만드세요.";
const DROPPED = '문서 제안은 질문에서 문서를 만들어 달라고 할 때만 보여 줍니다. 예: "환불 처리 문서 작성해줘"';
const GONE = "만든 문서를 찾을 수 없습니다(옮기거나 지웠을 수 있습니다).";
const GONE_FOLDER = "만든 폴더를 찾을 수 없습니다(옮기거나 지웠을 수 있습니다).";

// What the person typed and ticked, per "answer/note": a redraw of the answer keeps it.
const typed = new Map();
const folders = new Map();  // project -> the labels of the people's folders, once asked

const spaced = (path) => String(path).replaceAll("_", " ");
const folderKey = (text) => String(text).trim().replace(/[\s_]+/g, "_").toLowerCase();
const alone = (note) => !note.title && !note.body;  // a folder by itself

const stateOf = (entry) => JSON.stringify([(entry.wiki_notes || []).map((n) => n.made || null)]);

// The line of an answer whose proposal is not shown, or null.
function hint(entry) {
  const lines = [entry.wiki_dropped > 0 && DROPPED,
    entry.wiki_skipped > 0 && `제안 ${num(entry.wiki_skipped)}개는 너무 길거나 형식이 맞지 않아 뺐습니다.`].filter(Boolean);
  return lines.length ? lines.map((line) => h("p", { class: "wn-hint" }, line)) : null;
}

// context: {app, code(text, lang, key), table(align, head, rows, key)}. Null when the answer proposed nothing.
export function box(entry, context) {
  const notes = Array.isArray(entry.wiki_notes) ? entry.wiki_notes : [];
  if (!notes.length) {
    const lines = hint(entry);
    return lines && h("div", { class: "wikinotes-hint" }, lines);
  }
  const root = h("section", { class: "wikinotes", "aria-label": "위키 문서 제안" });
  root.held = { entry, context, project: context.app.state.id, errors: new Map(), running: false };
  draw(root);
  loadFolders(root);
  return root;
}

// Draws the box again when what the server says of the made pages has changed, and nobody is typing in it.
export function update(element, entry) {
  const root = element.querySelector(".wikinotes");
  if (!root || root.held.running || root.contains(document.activeElement) || root.drawn === stateOf(entry)) return;
  root.held.entry = entry;
  draw(root);
}

async function loadFolders(root) {
  const { context, project } = root.held;
  if (folders.has(project)) return;
  try {
    const found = await context.app.api(`${context.app.base(project)}/wiki`);
    folders.set(project, (found.folders || []).filter((f) => !f.system).map((f) => spaced(f.path)));
  } catch {
    return;  // no list to choose from; a name can still be typed
  }
  draw(root);
}

function values(entry, note) {
  const key = `${entry.id}/${note.n}`;
  if (!typed.has(key)) typed.set(key, { title: note.title, folder: note.folder, checked: true });
  return typed.get(key);
}

const waiting = (note) => !note.made || note.made.gone;

function draw(root) {
  const { entry, context } = root.held;
  const notes = entry.wiki_notes;
  const open = notes.filter(waiting);
  const names = folders.get(root.held.project) || [];
  const listId = `wn-folders-${entry.id}`;
  const go = btn("", () => make(root), { kind: "primary small wn-go", attrs: { "data-key": `${entry.id}-wn-go` } });
  root.go = go;
  root.drawn = stateOf(entry);
  fill(root,
    h("h3", { class: "wn-head" }, `위키 문서 제안 · ${num(notes.length)}개`),
    h("datalist", { id: listId }, names.map((name) => h("option", { value: name }))),
    h("ul", { class: "wn-list" }, notes.map((note) => (waiting(note) ? row(root, note, listId, names) : done(context, note)))),
    open.length > 0 && h("div", { class: "wn-foot" }, h("p", { class: "help" }, AI), go),
    hint(entry),
    h("p", { class: "wn-print" }, `위키 문서 제안: ${notes.map((n) => [n.folder, n.title].filter(Boolean).join("/")).join(", ")}`));
  paintButton(root);
}

function paintButton(root) {
  const { entry, running } = root.held;
  const picked = entry.wiki_notes.filter(waiting).filter((note) => values(entry, note).checked);
  const untitled = picked.some((note) => !alone(note) && !values(entry, note).title.trim());
  const why = running ? "만드는 중입니다" : !picked.length ? "만들 것을 고르세요" : untitled ? "제목을 입력하세요" : "";
  const left = entry.wiki_notes.filter(waiting).length;
  const again = picked.length > 0 && picked.every((note) => note.made?.gone);
  fill(root.go, running && h("span", { class: "spin", "aria-hidden": "true" }),
    running ? "만드는 중…" : again ? "다시 만들기" : left === 1 ? "만들기" : `${num(picked.length)}개 만들기`);
  root.go.setAttribute("aria-disabled", String(!!why));
  if (why) root.go.setAttribute("data-tip", why);
  else root.go.removeAttribute("data-tip");
}

const address = (app, path, folder) => `#/${encodeURIComponent(app.state.id)}/wiki`
  + (folder ? "" : `/${path.split("/").map(encodeURIComponent).join("/")}`);

function done(context, note) {
  const { path, title, folder } = note.made;
  const parts = String(path).split("/");
  const shown = folder ? `폴더 ${spaced(path)}` : [spaced(parts.slice(0, -1).join("/")), title].filter(Boolean).join("/");
  return h("li", { class: "wn-note made" },
    h("p", { role: "status" }, icon("tick", "s14"), h("span", null, `만들었습니다 · ${shown}`)),
    h("a", { href: address(context.app, path, folder), "data-key": `wn-open-${note.n}` },
      folder ? "위키 보기" : "위키에서 열기"));
}

function row(root, note, listId, names) {
  const { entry, context, errors } = root.held;
  const value = values(entry, note);
  const id = `wn-${entry.id}-${note.n}`;
  const only = alone(note);
  const chip = h("span", { class: "chip info wn-new" }, "새 폴더");
  const paintChip = () => {
    const given = folderKey(value.folder);
    chip.hidden = !given || names.some((name) => folderKey(name) === given);
  };
  const include = h("input", { type: "checkbox", checked: value.checked, "data-key": `${id}-on`,
    "aria-label": `${only ? `${note.folder} 폴더` : note.title} 만들기에 넣기`,
    onchange: (e) => { value.checked = e.currentTarget.checked; paintButton(root); } });
  const field = (name, label, attrs) => {
    const input = h("input", { type: "text", class: "input", id: `${id}-${name}`, value: value[name], autocomplete: "off",
      "data-key": `${id}-${name}`, ...attrs,
      oninput: (e) => { value[name] = e.currentTarget.value; paintChip(); paintButton(root); } });
    return h("div", { class: `wn-field wn-${name}` }, h("label", { for: input.id }, label), input);
  };
  paintChip();
  const failed = errors.get(note.n);
  const gone = note.made?.gone && (note.made.folder ? GONE_FOLDER : GONE);
  const said = failed?.error || gone || "";
  return h("li", { class: "wn-note" }, include,
    h("div", { class: "wn-body" },
      h("div", { class: "wn-row" }, !only && field("title", "제목", { maxlength: "120" }),
        field("folder", "폴더", { maxlength: "120", list: listId, placeholder: "노트" }), chip),
      only ? h("p", { class: "help" }, "문서 없이 폴더만 만듭니다.") : preview(root, note, id),
      note.notices?.length > 0 && h("ul", { class: "wn-notices" },
        note.notices.map((n) => h("li", null, icon("warn", "s14"), h("span", null, n.text)))),
      h("p", { class: `wn-out${failed ? " error" : ""}`, role: "status" }, said,
        said && failed?.path && [" ", h("a", { href: address(context.app, failed.path), "data-key": `${id}-there` }, "열기")])));
}

function preview(root, note, id) {
  const { entry, context } = root.held;
  let blocks = 0;
  const code = (text, { lang } = {}) => context.code(text, lang, `${id}-code-${blocks++}`);
  const shown = h("div", { class: "wn-preview md", tabindex: "0", role: "region", "aria-label": `${note.title} 미리 보기`,
    "data-scroll": `${id}-preview` });
  const fill_ = () => {
    if (shown.childElementCount) return;
    shown.append(...[renderText(note.body, {
      // an app as its placeholder (it runs once the note is in the wiki), SVG, charts and KPI tiles drawn (wikiapps.js)
      ...faithfulHooks(context.app, { mode: "proposal", plain: code }),
      table: (align, head, rows) => context.table(align, head, rows, `${id}-table-${blocks++}`),
      deck: (text) => code(text),
      openExternal: context.app.openExternal,
    })].flat().filter(Boolean));
  };
  const one = entry.wiki_notes.length === 1;
  const box = h("details", { open: one, ontoggle: (e) => { if (e.currentTarget.open) fill_(); } },
    summary(`미리 보기 · ${num(note.body.length)}자`, { "data-key": `${id}-more` }), shown);
  if (one) fill_();
  return box;
}

async function make(root) {
  const held = root.held;
  const { entry, context } = held;
  const { app } = context;
  if (root.go.getAttribute("aria-disabled") === "true") return;
  const picked = entry.wiki_notes.filter(waiting).filter((note) => values(entry, note).checked);
  const items = picked.map((note) => {
    const value = values(entry, note);
    return { n: note.n, folder: value.folder, ...(alone(note) ? {} : { title: value.title }) };
  });
  held.running = true;
  held.errors.clear();
  paintButton(root);
  let reply;
  try {
    reply = await app.api(`${app.base(held.project)}/chats/${context.cid}/entries/${encodeURIComponent(entry.id)}/wiki-notes`,
      "POST", { items });
  } catch (error) {
    held.running = false;
    picked.forEach((note) => held.errors.set(note.n, { error: error.message }));
    draw(root);
    return;
  }
  held.running = false;
  for (const made of reply.made) {
    const note = entry.wiki_notes.find((n) => n.n === made.n);
    if (note) note.made = { path: made.path, title: made.title, folder: made.folder, gone: false };
  }
  for (const failed of reply.failed) held.errors.set(failed.n, failed);
  const pages = reply.made.filter((made) => !made.folder).length;
  if (pages) toast(`위키 문서 ${num(pages)}개를 초안으로 만들었습니다.`);
  else if (reply.made.length) toast("폴더를 만들었습니다.");
  if (reply.made.length) {
    folders.delete(held.project);
    app.wikiChanged();
  }
  draw(root);
  loadFolders(root);
  if (!root.go.isConnected) root.querySelector(".wn-note.made a")?.focus({ preventScroll: true });
}
