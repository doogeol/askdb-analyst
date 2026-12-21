// One table of a wiki page in a window of its own, opened from the link under it (wiki.js). The address is
// `/?table#project=…&page=…&n=…` (and `t` the theme, `k` the keyword colours, `z` the zoom, `u` when text was not saved at the click): a reload
// reads the same again, and nothing of it is sent to the server but the page's path. The window reads the saved page,
// secrets masked, once; it writes nothing and starts no timer, sync or autosave.
import { h } from "./ui.js";
import * as markdown from "./markdown.js";
import * as keywords from "./keywords.js";
import { hooks, linkKey } from "./wikiview.js";
import { createZoom } from "./wikizoom.js";
import { LINK_MARK, tablesOf, withoutFront } from "./wikitext.js";
import { isPage } from "./wikipath.js";

const GONE = "이름이 바뀌었거나 지워졌을 수 있습니다. 위키에서 다시 여세요.";
const UNSAVED = "저장되지 않은 글이 있어 저장된 내용을 보여 줍니다. 화면에서 고치던 표와 다를 수 있습니다.";
const DRAFT = "이 문서에는 저장하지 못한 글이 있습니다. 여기에는 저장된 내용만 보입니다.";

const root = document.documentElement;
const given = new URLSearchParams(location.hash.slice(1));
const $ = (id) => document.getElementById(id);
const scroll = $("tw-scroll"), sheet = $("tw-sheet"), title = $("tw-title"), notes = $("tw-notes"), percent = $("tw-zoom");

const theme = given.get("t");
if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
// 중요 키워드 색 강조 as the opening window had it (wiki.js keywordsWord): "mode-strength-kinds-cells"; normalize() keeps
// only what it knows, so an edited address can only pick one of the choices.
const [kwMode, kwStrength, kwKinds = "nwdt", kwCells] = String(given.get("k") || "").split("-");
keywords.setPrefs({ mode: kwMode, strength: kwStrength, cells: kwCells === "1",
  kinds: Object.fromEntries(keywords.TOGGLED.map((kind) => [kind, kwKinds.includes(kind)])) });
keywords.applyRoot(root);
root.setAttribute("data-mode", matchMedia("(min-width: 1024px)").matches ? "desktop" : "app");

const keep = (name, value) => {
  if (value === null) given.delete(name); else given.set(name, value);
  history.replaceState(null, "", `${location.pathname}${location.search}#${given}`);
};

const say = (text) => notes.append(h("p", null, text));
const only = (text) => sheet.replaceChildren(h("p", { class: "tw-msg", role: "alert" }, text));

// The zoom of the wiki (Ctrl+wheel, pinch, Ctrl + / - / 0); this window's own, kept in its address.
function zooming() {
  const app = { state: { mode: "desktop" }, pref: () => ({ zoom: Number(given.get("z")) }),
    setPref: (_, value) => keep("z", value.zoom === 1 ? null : value.zoom) };
  const zoomer = createZoom({ app, col: document.body, host: document.body, changed: paint });
  document.querySelector(".wk-zoomcue")?.classList.add("tw-zoomcue");
  function paint() {
    percent.hidden = zoomer.value() === 1;
    percent.textContent = zoomer.word();
    percent.setAttribute("aria-label", `확대 ${zoomer.word()}, 100%로`);
  }
  percent.addEventListener("click", () => zoomer.reset());
  addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && !e.altKey && zoomer.key(e)) e.preventDefault(); });
  paint();
}

async function read(path) {
  let response;
  try {
    response = await fetch(path);
  } catch {
    throw new Error("서버와 연결할 수 없습니다. askdb가 실행 중인지 확인하고 새로고침하세요.");
  }
  const reply = await response.json().catch(() => ({}));
  if (response.status === 401) throw new Error("세션이 끝났습니다. askdb를 다시 연 뒤 새로고침하세요.");
  if (response.status === 404) throw new Error(`${reply.error || "찾을 수 없습니다."} ${GONE}`);
  if (!response.ok) throw new Error(reply.error || `HTTP ${response.status}`);
  return reply;
}

const address = (project, path) => `/#/${encodeURIComponent(project)}/wiki/${(path === "index.md" ? ["index", "index"] : path.split("/")).map(encodeURIComponent).join("/")}`;

function cellHooks(project, base, rel, names, links) {
  const out = (path, label) => h("a", { class: "wk-link", href: address(project, path), target: "_blank", rel: "noopener" }, label);
  return {
    ...hooks({ base, rel }),
    wikilink: (node) => {
      const words = node.label || (node.target ? (node.heading ? `${node.target} > ${node.heading}` : node.target) : node.heading);
      const to = node.target && Object.hasOwn(names, linkKey(node.target)) ? names[linkKey(node.target)] : null;
      return to ? out(to, words) : h("span", null, words);
    },
    tag: (node) => h("span", { class: "chip edge" }, `#${node.name}`),
    fileRef: (value) => {
      const found = value.startsWith(LINK_MARK) && links[Number(value.slice(LINK_MARK.length))];
      return found ? out(found.path, found.label) : null;
    },
    table: (align, head, rows) => {
      const side = (i) => (align[i] === "right" ? "n" : null);
      return h("table", { class: "tw-table" },
        h("thead", null, h("tr", null, head.map((cell, i) => h("th", { scope: "col", class: side(i) }, cell)))),
        h("tbody", null, rows.map((cells) => h("tr", null, cells.map((cell, i) => h("td", { class: side(i) }, cell))))));
    },
  };
}

async function show() {
  const project = given.get("project") || "", rel = given.get("page") || "", n = Number(given.get("n"));
  const parts = rel.split("/");
  if (!project || project.startsWith(".") || !isPage(rel) || parts.some((p) => !p || p === "." || p === "..")
    || !Number.isInteger(n) || n < 1) { only("주소가 올바르지 않습니다. 위키에서 다시 여세요."); return; }
  const base = `/api/projects/${encodeURIComponent(project)}`;
  const found = await read(`${base}/wiki/pages/${(rel === "index.md" ? ["index", "index"] : parts).map(encodeURIComponent).join("/")}`);
  title.textContent = found.title;
  document.title = `${found.title} · 표 ${n}`;
  if (given.has("u")) { say(UNSAVED); keep("u", null); } else if (found.draft) say(DRAFT);
  // the listing is read only when a link may lead to another page
  const text = withoutFront(found.text);
  const listing = text.includes("[[") || text.includes(".md)") || text.includes(".mdx)") ? await read(`${base}/wiki`).catch(() => ({})) : {};
  const tables = tablesOf(found.text, found.title, rel, new Set((listing.pages || []).map((p) => p.path)));
  const chosen = tables[n - 1];
  if (!chosen) {
    only(tables.length ? `이 문서에는 ${n}번째 표가 없습니다. 지금 표는 ${tables.length}개입니다. 문서에서 다시 여세요.`
      : "이 문서에는 이제 표가 없습니다.");
    return;
  }
  sheet.replaceChildren(...markdown.render([chosen.block], cellHooks(project, base, rel, listing.names || {}, chosen.links)));
}

zooming();
show().catch((error) => only(error.message || String(error)));
