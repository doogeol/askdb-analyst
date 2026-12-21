// What the wiki draws around its text (design wiki editor 3.7, 4.4, 4.5, 7.5): the render hooks for markdown.js
// (pictures, uploaded HTML documents, callouts, the source line of each block, live task boxes), the outline, the
// live preview and the info pane. Text is data: it becomes text nodes only; an address is never made a link or a
// request except the one asset route below.
import { h, icon, btn, iconButton, num, openMenu, toast, mark } from "./ui.js";
import { stateWord } from "./wikitree.js";
import { dueFields } from "./wikidue.js";

const ASSET = /^[0-9a-f]{20}\.(?:png|jpg|gif|webp)$/;
const DOC = /^[0-9a-f]{20}\.html$/;
const SCHEME = /^[A-Za-z][A-Za-z0-9+.-]*:|^[/\\]|\\|%|\?|#/;   // anything but a plain relative path
export const MIN_WIDTH = 40, MAX_WIDTH = 12000;
const CALLOUTS = { note: ["info", "info", "노트"], info: ["info", "info", "정보"], tip: ["good", "tick", "도움말"],
  warn: ["warn", "warn", "주의"], caution: ["crit", "warn", "경고"] };

// The asset route of the server, the only address a picture or a document is ever drawn from.
export const assetUrl = (base, name) => `${base}/wiki/assets/${name}`;

// The file name when `src`, read from the folder of the page `rel`, is exactly `assets/<name>` at the top of the
// wiki and the name is of the kind `pattern`; otherwise null.
function storedName(rel, src, pattern) {
  if (typeof src !== "string" || !src || SCHEME.test(src)) return null;
  const parts = String(rel).split("/").slice(0, -1);
  for (const part of src.split("/")) {
    if (part === "..") { if (!parts.length) return null; parts.pop(); } else if (part !== "." && part !== "") parts.push(part);
  }
  return parts.length === 2 && parts[0] === "assets" && pattern.test(parts[1]) ? parts[1] : null;
}

export const assetName = (rel, src) => storedName(rel, src, ASSET);   // a picture, and only a picture
export const docName = (rel, src) => storedName(rel, src, DOC);       // an uploaded HTML document

// How a page at `rel` writes the address of a stored picture.
export const imagePath = (rel, name) => `${"../".repeat(String(rel).split("/").length - 1)}assets/${name}`;

// --- an uploaded HTML document (design wiki html 7, 8) ----------------------------------------------
//
// The file is shown in a frame with every sandbox restriction, from a route with its own strict policy: no script
// of it runs and it asks for nothing. The bar above the frame is askdb's own. Events over the frame stay in the
// frame, so for Ctrl+wheel a transparent shield is laid over it while Ctrl (Cmd) is down.

export const DOC_SAID = "올린 HTML 문서 · 스크립트와 외부 자원은 차단됩니다";
export const DOC_LINKS = "문서 안의 링크는 열리지 않습니다.";
export const DOC_ZOOM_TIP = "HTML 문서 안을 클릭한 뒤에는 Ctrl+휠이 듣지 않습니다. 이 버튼을 쓰거나 문서 밖을 한 번 클릭하세요.";

// What the upload of one file or more is worth saying, in one message; "" when nothing is.
export function docNotice(replies) {
  const said = [];
  const changed = replies.find((r) => r.encoding && r.encoding !== "UTF-8");
  if (changed) said.push(`${changed.encoding} 파일을 UTF-8로 바꿔 저장했습니다.`);
  const broken = replies.find((r) => r.note);
  if (broken) said.push(`${broken.note}.`);
  const outside = replies.reduce((sum, r) => sum + (Number(r.outside) || 0), 0);
  if (outside > 0) said.push(`따로 저장된 그림·글꼴·스타일 ${num(outside)}개는 보이지 않습니다. 파일 하나에 모두 들어 있는 HTML만 그대로 보입니다.`);
  return said.join(" ");
}

const shields = (show) => {
  for (const shield of document.querySelectorAll(".wk-html-shield")) shield.hidden = !show;
};
if (typeof document !== "undefined") {
  document.addEventListener("keydown", (e) => { if (e.key === "Control" || e.key === "Meta") shields(true); }, true);
  document.addEventListener("keyup", (e) => { if (e.key === "Control" || e.key === "Meta") shields(false); }, true);
  document.addEventListener("visibilitychange", () => shields(false));
  addEventListener("blur", () => shields(false));
}

// `zoom`: the wiki's zoom ({value, word, step, reset}); `big`: the card inside the full-size window.
function htmlCard(base, name, title, zoom, big = null) {
  const words = title.trim() || "HTML 문서";
  const url = assetUrl(base, name);
  const frame = h("iframe", { sandbox: "", src: url, title: words, loading: "lazy", referrerpolicy: "no-referrer" });
  const shield = h("div", { class: "wk-html-shield", "aria-hidden": "true", hidden: true });
  const view = h("div", { class: "wk-html-view" }, frame, shield);
  view.addEventListener("pointerenter", (e) => { if (e.ctrlKey || e.metaKey) shield.hidden = false; });
  // a shield left up by a missed key never takes more than one event
  shield.addEventListener("pointerdown", () => { shield.hidden = true; });
  shield.addEventListener("wheel", (e) => { if (!(e.ctrlKey || e.metaKey)) shield.hidden = true; }, { passive: true });
  const percent = zoom && h("button", { type: "button", class: "btn quiet small wk-html-pct", title: DOC_ZOOM_TIP,
    "aria-label": `확대 ${zoom.word()}, 100%로`, onclick: () => zoom.reset() }, zoom.word());
  const stepped = (direction) => zoom.step(direction);
  const zoomTool = (label, words_, direction) => h("button", { type: "button", class: "btn quiet small", title: DOC_ZOOM_TIP,
    "aria-label": words_, onclick: () => stepped(direction) }, label);
  const large = !big && btn("크게 보기", () => openBig(base, name, title, zoom, large), { kind: "quiet small", glyph: "full",
    attrs: { "data-key": `wk-html-big ${name}` } });
  const bar = h("div", { class: "wk-html-bar" },
    icon("doc"), h("span", { class: "wk-html-name" }, words), h("span", { class: "wk-html-said" }, DOC_SAID),
    h("span", { class: "wk-html-tools" },
      zoom && [zoomTool("−", "축소", -1), percent, zoomTool("+", "확대", 1)],
      btn("다시 불러오기", () => { frame.setAttribute("src", url); }, { kind: "quiet small", glyph: "sync",
        attrs: { "data-key": `wk-html-again ${name}` } }),
      large,
      h("a", { class: "btn quiet small", href: `${url}/file`, download: `${words}.html` }, icon("down"), "내려받기"),
      big && btn("닫기", big, { kind: "quiet small", glyph: "x", attrs: { "data-key": "wk-html-close" } })));
  return h("div", { class: "card wk-html" }, bar, view, h("p", { class: "wk-html-hint" }, DOC_LINKS));
}

// The same card, large, in a window of its own (Esc or a click outside closes it).
function openBig(base, name, title, zoom, opener) {
  const dialog = h("dialog", { class: "wk-html-window", "aria-label": title || "HTML 문서" });
  // the window stands outside the page column, so its buttons also set the window's own zoom
  const put = () => dialog.style.setProperty("--wk-zoom", String(zoom ? zoom.value() : 1));
  const own = zoom && { value: zoom.value, word: zoom.word,
    step: (direction) => { zoom.step(direction); put(); said(); }, reset: () => { zoom.reset(); put(); said(); } };
  const said = () => {
    const percent = dialog.querySelector(".wk-html-pct");
    if (percent) percent.textContent = zoom.word();
  };
  put();
  dialog.append(htmlCard(base, name, title, own, () => dialog.close()));
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  const away = () => dialog.close();   // the person went to another page
  dialog.addEventListener("close", () => {
    removeEventListener("hashchange", away);
    dialog.remove();
    if (opener.isConnected) opener.focus({ preventScroll: true });
  }, { once: true });
  addEventListener("hashchange", away);
  document.body.append(dialog);
  dialog.showModal();
}

// --- links between pages (design 5.2) ----------------------------------------------------------------

// The key of a link target or a name: NFC, all white space removed, lower case. The same rule as
// wiki_links.link_key (Python's `\s` also counts \x1c-\x1f and \x85 and not \ufeff; JavaScript's the other way).
export const linkKey = (text) => String(text).normalize("NFC").replace(/[\s\x1c-\x1f\x85]/gu, (c) => (c === "\ufeff" ? c : "")).toLowerCase();

// The page a relative link `href` written in the page `rel` names, when it is in `known` (a Set of listed paths):
// `..` and `.` are folded; a link that leaves wiki/ or names no listed page gives null.
export function resolvePage(rel, href, known) {
  let target = String(href);
  try { target = decodeURIComponent(target); } catch { return null; }
  if (!target || target.length > 300 || SCHEME.test(target) || !/\.mdx?$/i.test(target)) return null;
  const parts = String(rel).split("/").slice(0, -1);
  for (const part of target.split("/")) {
    if (part === "..") { if (!parts.length) return null; parts.pop(); } else if (part !== "." && part !== "") parts.push(part);
  }
  const path = parts.join("/").normalize("NFC");
  if (known.has(path)) return path;
  const other = path.endsWith(".mdx") ? path.slice(0, -1) : `${path}x`;   // `x.md` written, `x.mdx` there (or the reverse)
  return known.has(other) ? other : null;
}

// What a heading says, for matching `[[page#heading]]`.
const headingKey = (text) => linkKey(String(text).replace(/\s+#+\s*$/, ""));

// Scrolls to the heading named `text` inside `root` (the drawn page); true when there is one.
export function scrollToHeading(root, text) {
  if (!root) return false;
  const want = headingKey(text);
  const heads = [...root.querySelectorAll("h1, h2, h3, h4, h5, h6")];
  const plainKey = (title) => headingKey(title.replace(/^(?:\d+\.|\d+(?:\.\d+)+)\s+/, ""));
  const node = heads.find((head) => headingKey(head.textContent) === want)
    || heads.find((head) => plainKey(head.textContent) === plainKey(text));
  if (node) {
    node.scrollIntoView({ block: "start", behavior: calm() });
    return true;
  }
  // a long page drawn in parts: its outline knows the heading's line, which is then drawn
  for (const grown of growing(root)) {
    const outline = growers.get(grown).outline;
    const at = outline.find((item) => headingKey(item.text) === want)
      || outline.find((item) => plainKey(item.text) === plainKey(text));
    if (!at) continue;
    growers.get(grown).reach(at.line, Infinity);
    const node = grown.querySelector(`[data-line="${at.line}"]`);
    if (node) { node.scrollIntoView({ block: "start", behavior: calm() }); return true; }
  }
  return false;
}

const wordsOf = (node) => (node.label || (node.target ? (node.heading ? `${node.target} > ${node.heading}` : node.target) : node.heading));

// The hooks wiki.js adds to the context of markdown.render. `live`: task boxes can be ticked (onTask(line)).
// `links`: {names, open(rel, heading), create(title), search(text)}: where wikilinks and #tags lead (wiki.js).
// `zoom`: the wiki's zoom, for the buttons of a document card.
export function hooks({ base, rel, live = false, onTask, links = null, zoom = null }) {
  return {
    // a paragraph that holds only this image: an uploaded document stands there as a block
    embed: (node) => {
      const name = docName(rel, node.src);
      return name ? htmlCard(base, name, node.alt, zoom) : null;
    },
    wikilink: !links ? undefined : (node) => {
      if (!node.target) {   // [[#heading]]: in this page
        const jump = (e) => { if (!scrollToHeading(e.currentTarget.closest(".wk-prose, .wk-preview, .md"), node.heading)) toast("그 제목을 찾지 못했습니다"); };
        return h("button", { type: "button", class: "wk-link", role: "link", "data-key": `wk-to #${node.heading}`, onclick: jump }, wordsOf(node));
      }
      const to = links.names[linkKey(node.target)];
      if (to) {
        return h("button", { type: "button", class: "wk-link", role: "link", "data-key": `wk-to ${to}`,
          onclick: () => links.open(to, node.heading) }, wordsOf(node));
      }
      const offer = (e) => openMenu(e.currentTarget, [{ label: "이 이름으로 새 노트 만들기", icon: "plus", onSelect: () => links.create(node.target) }]);
      return h("button", { type: "button", class: "wk-link broken", role: "link", title: "없는 문서", "aria-haspopup": "menu",
        "data-key": `wk-to-new ${node.target}`, onclick: offer }, wordsOf(node), h("span", { class: "sr" }, " (없는 문서)"));
    },
    tag: !links ? undefined : (node) => h("button", { type: "button", class: "wk-tag chip edge", "data-key": `wk-tag ${node.name}`,
      onclick: () => links.search(`#${node.name}`) }, `#${node.name}`),
    image: (node) => {
      // inside a line, a list or a table a document has no room: its name, in words
      if (docName(rel, node.src)) return h("span", { class: "md-img wk-htmlref" }, `[HTML 문서: ${node.alt}]`);
      const name = assetName(rel, node.src);
      if (!name) return null;   // another address: the text [이미지: …], nothing is requested
      const width = Number(node.width) >= MIN_WIDTH && Number(node.width) <= MAX_WIDTH ? String(node.width) : null;
      return h("img", { class: "wk-img", src: assetUrl(base, name), alt: node.alt, width, loading: "lazy", decoding: "async" });
    },
    callout: (block, children) => {
      const [tone, glyph, word] = CALLOUTS[block.kind] || CALLOUTS.note;
      return h("div", { class: `callout ${tone} wk-callout`, role: "note" }, icon(glyph),
        h("div", { class: "body" }, h("p", { class: "head" }, block.title ? `${word} · ${block.title}` : word), children));
    },
    block: (block, node) => {
      if (!(node instanceof Element)) return;
      node.setAttribute("data-line", String(block.line));
      if (block.end) node.setAttribute("data-end", String(block.end));
    },
    item: (item, li) => {
      if (!item.line) return;
      li.setAttribute("data-line", String(item.line));
      const box = li.querySelector(":scope > input[type=checkbox]");
      if (live && box) {
        box.disabled = false;
        box.addEventListener("change", () => onTask?.(item.line));
      }
    },
  };
}

// --- the outline -----------------------------------------------------------------------------------

const plain = (nodes) => nodes.map((n) => (n.children ? plain(n.children) : n.type === "wikilink" ? wordsOf(n)
  : n.type === "tag" ? `#${n.name}` : n.text ?? n.alt ?? (n.type === "br" ? " " : ""))).join("");

// The headings of parsed blocks: [{level, text, line}].
export function outlineOf(blocks) {
  const found = [];
  const walk = (list) => {
    for (const block of list) {
      if (block.type === "heading") found.push({ level: block.level, text: plain(block.inline).trim(), line: block.line });
      if (block.blocks) walk(block.blocks);
    }
  };
  walk(blocks);
  return found;
}

// --- long pages: read and drawn in parts (display only; the text itself is never cut) ----------------------
//
// markdown.js reads a text of up to WHOLE characters at once and shows a longer one as plain text. A longer page is
// cut at blank lines outside code fences into parts of about PART characters, each read on its own (`partsOf`).
// `grow` draws the parts: the first ones at once, the rest a part at a time while the browser is idle, up to AUTO
// characters; past that a 더 보기 button draws the next AUTO. The outline of such a page comes from its lines
// (`textOutline`), so that every heading is listed before its part is drawn; `reach` draws up to a line on demand.

export const WHOLE = 200_000;   // characters markdown.js reads at once (its LIMIT)
const PART = 50_000, FIRST = 100_000, AUTO = 1_000_000, REACH_MOST = 3_000_000;
const FENCE_LINE = /^ {0,3}(?:```|~~~)/gm;

const linesIn = (text, from, to) => {
  let n = 0;
  for (let at = text.indexOf("\n", from); at >= 0 && at < to; at = text.indexOf("\n", at + 1)) n++;
  return n;
};

// How many of the sorted offsets `list` are below `at`.
function below(list, at) {
  let lo = 0, hi = list.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (list[mid] < at) lo = mid + 1; else hi = mid; }
  return lo;
}

// The end of the part that starts at `from`: a blank line soon after PART characters, else the next line end; never
// inside a code fence (a fence longer than a part stays whole). -1: the rest is one part.
function cutAfter(text, from, fences) {
  let at = from + PART;
  for (;;) {
    const first = text.indexOf("\n", at);
    if (first < 0) return -1;
    let cut = first;
    for (let nl = first, n = 0; nl >= 0 && n < 4000 && nl < at + PART; nl = text.indexOf("\n", nl + 1), n++) {
      let j = nl + 1;
      while (text.charCodeAt(j) === 32 || text.charCodeAt(j) === 9) j++;
      if (text.charCodeAt(j) === 10) { cut = nl; break; }
    }
    const open = below(fences, cut);
    if (open % 2 === 0) return cut;
    if (open >= fences.length) return -1;   // a fence never closed: the rest is one part
    at = fences[open] + 1;
  }
}

// [{text, line}]: `line` is the number of lines before the part. A text of up to WHOLE characters is one part.
export function partsOf(text) {
  if (text.length <= WHOLE) return [{ text, line: 0 }];
  const fences = [];
  for (const found of text.matchAll(FENCE_LINE)) fences.push(found.index);
  const parts = [];
  let from = 0, line = 0;
  while (text.length - from > PART) {
    const cut = cutAfter(text, from, fences);
    if (cut < 0) break;
    parts.push({ text: text.slice(from, cut), line });
    line += linesIn(text, from, cut) + 1;
    from = cut + 1;
  }
  parts.push({ text: text.slice(from), line });
  return parts;
}

// Line numbers of parsed blocks moved down by `by` (a part's blocks count from its own first line).
export function shiftLines(blocks, by) {
  if (!by) return blocks;
  const walk = (list) => {
    for (const block of list || []) {
      if (typeof block.line === "number") block.line += by;
      if (typeof block.end === "number") block.end += by;
      walk(block.blocks);
      for (const item of block.items || []) {
        if (typeof item.line === "number") item.line += by;
        walk(item.children);
      }
    }
  };
  walk(blocks);
  return blocks;
}

// The headings of a long text from its lines ({level, text, line}), outside code fences. A heading's words lose
// the marks of links and emphasis; display only.
export function textOutline(text) {
  const found = [];
  const heading = /^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$/;
  let fence = false, line = 0;
  for (let from = 0; from <= text.length; line++) {
    let to = text.indexOf("\n", from);
    if (to < 0) to = text.length;
    const head = text.charCodeAt(from);
    // only lines that may matter are cut out of the text: a fence (` or ~) or a heading (#), after up to 3 spaces
    if (head === 35 || head === 96 || head === 126 || head === 32) {
      const row = text.slice(from, Math.min(to, from + 1000));
      if (/^ {0,3}(?:```|~~~)/.test(row)) fence = !fence;
      else if (!fence) {
        const hit = heading.exec(row);
        if (hit) {
          const words = hit[2].replace(/!?\[\[([^\]|]*)\|?([^\]]*)\]\]/g, (all, a, b) => b || a)
            .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/[*_`~]+/g, "").trim();
          found.push({ level: Math.min(hit[1].length, 4), text: words, line: line + 1 });
        }
      }
    }
    from = to + 1;
  }
  return found;
}

const growers = new WeakMap();
const idle = (run) => (typeof requestIdleCallback === "function" ? requestIdleCallback(run, { timeout: 400 }) : setTimeout(run, 16));
const sameParts = (a, b) => !!a && !!b && a.line === b.line && a.text === b.text;

// Draws `parts` into `root` with `draw(part) -> [Node]`. Options: `whole` (all at once: the block editor counts on
// every block being there), `outline` (of the whole text), `reuse` (an earlier root of the same view: its parts
// that are unchanged and in the same lines are moved over, not drawn again).
export function grow(root, parts, draw, { whole = false, outline = [], reuse = null } = {}) {
  const before = reuse && growers.get(reuse);
  const state = { parts, nodes: [], next: 0, drawn: 0, budget: whole ? Infinity : Math.max(AUTO, before?.budget || 0),
    after: [], outline, more: null, timer: 0, seen: false, tries: 0 };
  root.classList.add("wk-grow");
  growers.set(root, state);

  const one = () => {
    const i = state.next++, part = parts[i];
    const kept = before && sameParts(before.parts[i], part) && before.nodes[i];
    const nodes = kept || draw(part);
    state.nodes[i] = nodes;
    if (state.more) state.more.before(...nodes); else root.append(...nodes);
    state.drawn += part.text.length;
    return nodes;
  };
  const told = (added) => { if (added.length) for (const run of state.after) run(added); };

  function paintMore() {
    const rest = state.next < parts.length && state.drawn >= state.budget;
    if (!rest) { state.more?.remove(); state.more = null; return; }
    let left = 0;
    for (let i = state.next; i < parts.length; i++) left += parts[i].text.length;
    const button = btn(`더 보기 (남은 글 ${num(left)}자)`, () => {
      state.budget = state.drawn + AUTO;
      const added = one();
      told(added);
      const first = added.find((node) => node instanceof HTMLElement);
      if (first) { first.setAttribute("tabindex", "-1"); first.focus({ preventScroll: true }); }
      schedule();
    }, { kind: "small", attrs: { "data-key": "wk-grow-more" } });
    const row = h("div", { class: "row wk-grow-more" }, button,
      h("span", { class: "help" }, "긴 문서라 나누어 보여 줍니다. 글은 모두 그대로 있습니다."));
    if (state.more) state.more.replaceWith(row); else root.append(row);
    state.more = row;
  }

  function tick() {
    state.timer = 0;
    if (!root.isConnected) {   // replaced by a newer drawing (or not yet shown): stop, or wait a little
      if (state.seen || ++state.tries > 40) return;
      state.timer = idle(tick);
      return;
    }
    state.seen = true;
    const until = performance.now() + 12, added = [];
    do added.push(...one()); while (state.next < parts.length && state.drawn < state.budget && performance.now() < until);
    told(added);
    schedule();
  }

  function schedule() {
    if (state.next < parts.length && state.drawn < state.budget && !state.timer) state.timer = idle(tick);
    paintMore();
  }

  state.reach = (line, most = REACH_MOST) => {
    const added = [];
    let spent = 0;
    while (state.next < parts.length && parts[state.next].line < line && spent < most) {
      spent += parts[state.next].text.length;
      added.push(...one());
    }
    state.budget = Math.max(state.budget, state.drawn);
    told(added);
    schedule();
  };

  // the first parts now (and every part an earlier drawing already had, unchanged)
  const first = [];
  do first.push(...one());
  while (state.next < parts.length && (state.drawn < (whole ? Infinity : FIRST)
    || (before && sameParts(before.parts[state.next], parts[state.next]) && before.nodes[state.next])));
  told(first);
  schedule();
  return root;
}

const growing = (container) => (container ? [container, ...container.querySelectorAll(".wk-grow")].filter((node) => growers.has(node)) : []);

// Every part up to `line` drawn now (the outline, a link to a heading, the caret in the preview). `most`: characters
// drawn at most by this call.
export function reach(container, line, most) {
  for (const root of growing(container)) growers.get(root).reach(line, most);
}

// `run(nodes)` for what is drawn later in the drawings inside `container` (the links under tables).
export function onGrown(container, run) {
  for (const root of growing(container)) growers.get(root).after.push(run);
}

// The outline of a drawing made by `grow` (all of its text), or null for one drawn whole at once.
export const grownOutline = (root) => (growers.get(root)?.outline || null);

// --- the live preview ---------------------------------------------------------------------------------

const watchers = new Set();
let pressed = false;
if (typeof document !== "undefined") {
  const press = (on) => () => {
    pressed = on;
    if (!on) for (const watcher of watchers) watcher.flush();
  };
  document.addEventListener("pointerdown", press(true), true);
  document.addEventListener("pointerup", press(false), true);
  document.addEventListener("pointercancel", press(false), true);
}

const calm = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

// config: {render(text) -> Node, onLine(line)}. `schedule(text)` draws 150 ms after the last change (400 ms
// over 20 000 characters), never during a pointer drag; `mark(line)` marks the block holding the caret.
export function createPreview({ render, onLine }) {
  const el = h("div", { class: "wk-preview wk-prose", role: "region", "aria-label": "미리보기", tabindex: "0", "data-keyscroll": "", "data-scroll": "wk-preview" });
  let timer = 0, held = null, line = 0, movedAt = 0;

  function paint(text) {
    held = null;
    const top = el.scrollTop;
    el.replaceChildren(render(text));
    reach(el, line);   // a long page: drawn at least down to the caret, so that the place read stays
    el.scrollTop = top;
    mark(line, false);
  }

  function mark(next, follow) {
    line = next;
    el.querySelector(".wk-here")?.classList.remove("wk-here");
    let target = null;
    for (const node of el.querySelectorAll("[data-line]")) {
      if (Number(node.getAttribute("data-line")) > line) break;
      target = node;
    }
    if (!target) return;
    target.classList.add("wk-here");
    if (!follow) return;
    movedAt = Date.now();
    const box = el.getBoundingClientRect(), at = target.getBoundingClientRect(), gap = 16;
    if (at.top < box.top) el.scrollTo({ top: el.scrollTop + at.top - box.top - gap, behavior: calm() });
    else if (at.bottom > box.bottom) el.scrollTo({ top: el.scrollTop + at.bottom - box.bottom + gap, behavior: calm() });
  }

  const watcher = {
    flush() { if (held !== null && !pressed) { clearTimeout(timer); paint(held); } },
  };
  watchers.add(watcher);

  el.addEventListener("click", (e) => {
    if (e.target.closest("button, a, input, select, textarea") || String(getSelection()).length) return;
    const block = e.target.closest("[data-line]");
    if (block) onLine(Number(block.getAttribute("data-line")), e.target);
  });

  return {
    el,
    // `text` is drawn after the delay; a later call replaces it.
    schedule(text) {
      held = text;
      clearTimeout(timer);
      // a long text waits longer (it is read again whole for its parts): up to 3 s for 30 MB and more
      timer = setTimeout(() => { if (pressed) return; paint(text); }, text.length > 20000 ? Math.min(3000, Math.max(400, Math.round(text.length / 10_000))) : 150);
    },
    now: (text) => { clearTimeout(timer); paint(text); },
    mark: (next) => { if (next !== line || !el.querySelector(".wk-here")) mark(next, true); },
    // The source scrolled without the caret moving: the preview follows in proportion.
    follow(box) {
      if (Date.now() - movedAt < 200) return;
      const own = box.scrollHeight - box.clientHeight;
      el.scrollTop = own > 0 ? (box.scrollTop / own) * (el.scrollHeight - el.clientHeight) : 0;
    },
    toLine(target) {
      reach(el, target, Infinity);   // asked for: drawn down to there, however far
      let found = null;
      for (const node of el.querySelectorAll("[data-line]")) {
        if (Number(node.getAttribute("data-line")) > target) break;
        found = node;
      }
      found?.scrollIntoView({ block: "start", behavior: calm() });
    },
    destroy() { clearTimeout(timer); watchers.delete(watcher); },
  };
}

// An excerpt as plain words: link syntax is cut to its label (`[[a|b]]` → b, `[[a]]` → a, `[x](y.md)` → x, an image to
// its alt), keyword markers (`{{k:…}}`, keywords.js) to their words, and the markers that open a line (heading, quote,
// list, task) are dropped. `from`/`to` (UTF-16 offsets of a part to keep marked, optional) are carried to the cleaned text. Input is capped and the patterns are bounded.
const EXCERPT_MAX = 800;
const LEAD = /^[ \t]*(?:(?:#{1,6}|>|[-*+]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?){1,4}/;
const SYNTAX = /!?\[\[([^\]\n|]{1,200})(?:\|([^\]\n]{0,200}))?\]\]|!?\[([^\]\n]{0,200})\]\(([^)\s]{1,300})\)/g;
const KEYWORD = /\{\{[a-z]:[^{}\n`]{0,196}\}\}/g;   // the closed marks of keywords.js markAt: the two markers go

export function plainExcerpt(value, from = -1, to = -1) {
  const text = String(value ?? "").slice(0, EXCERPT_MAX);
  const cuts = [];   // [start, end, replacement] in the original, in order
  const lead = LEAD.exec(text);
  if (lead) cuts.push([0, lead[0].length, ""]);
  const begin = lead ? lead[0].length : 0;
  SYNTAX.lastIndex = begin;
  for (let found = SYNTAX.exec(text); found; found = SYNTAX.exec(text)) {
    const label = found[1] !== undefined ? (found[2] !== undefined && found[2].trim() ? found[2] : found[1].replace(/\\$/, "").replace(/#.*$/, "")) : found[3];
    cuts.push([found.index, found.index + found[0].length, label.trim().replace(KEYWORD, (whole) => whole.slice(4, -2))]);
  }
  const linked = cuts.length;
  KEYWORD.lastIndex = begin;
  for (let found = KEYWORD.exec(text); found; found = KEYWORD.exec(text)) {
    const a = found.index, b = a + found[0].length;
    if (cuts.slice(0, linked).some(([x, y]) => a < y && b > x)) continue;   // inside a link: its label is what shows
    cuts.push([a, a + 4, ""], [b - 2, b, ""]);
  }
  cuts.sort((x, y) => x[0] - y[0]);
  let out = "", at = 0;
  const map = [];   // [originalStart, originalEnd, newStart, newEnd]
  for (const [a, b, label] of cuts) {
    out += text.slice(at, a);
    map.push([a, b, out.length, out.length + label.length]);
    out += label;
    at = b;
  }
  out += text.slice(at);
  const move = (p, end) => {
    let delta = 0;
    for (const [a, b, x, y] of map) {
      if (p >= b) delta = y - b;
      else if (p > a || (p === a && !end)) return end ? y : x;
      else break;
    }
    return p + delta;
  };
  const start = from >= 0 ? move(from, false) : -1, stop = to >= 0 ? move(to, true) : -1;
  return { text: out, start, end: stop };
}

// An excerpt with the link marked. The server counts code points, JavaScript counts UTF-16 units.
function excerptNodes(line) {
  if (typeof line === "string") return plainExcerpt(line).text;
  const chars = Array.from(String(line.text ?? ""));
  const from = Number(line.start), to = Number(line.end);
  const whole = chars.join("");
  if (!(from >= 0 && to > from && to <= chars.length)) return plainExcerpt(whole).text;
  const a = chars.slice(0, from).join("").length, b = a + chars.slice(from, to).join("").length;
  const clean = plainExcerpt(whole, a, b);
  if (!(clean.start >= 0 && clean.end > clean.start)) return clean.text;
  return mark(clean.text.slice(0, clean.start), clean.text.slice(clean.start, clean.end), clean.text.slice(clean.end));
}

// --- the info pane --------------------------------------------------------------------------------------

const MAX_ALIASES = 10, MAX_ALIAS = 60, MAX_TAGS = 20, MAX_TAG = 50;
const OUTLINE_SHOWN = 300;   // rows of the outline drawn at once (display only)
let infoSeq = 0;

// The pane: 개요, 백링크, 속성. wiki.js gives `setProps({aliases, tags}) -> Promise` and `go(path)`.
export function createInfo({ setProps, go, close, history, check, graph, activity }) {
  const id = ++infoSeq;
  const outline = h("div", { class: "wk-ioutline" });
  const links = h("div", { class: "wk-ilinks" });
  const props = h("div", { class: "wk-iprops" });
  const headOf = (name, text) => h("h3", { class: "wk-ihead", id: `wk-i${id}-${name}` }, text);
  const parts = { outline: headOf("outline", "개요"), links: headOf("links", "백링크"), props: headOf("props", "속성") };
  // The sheet's own head (shown when the pane is not docked: a phone's sheet, a narrow pane's overlay).
  const sheet = h("div", { class: "wk-ihead-bar" }, h("h2", { class: "wk-ititle" }, "정보"),
    iconButton("x", "닫기", () => close?.(), { tip: null }));
  sheet.lastChild.setAttribute("data-key", "wk-info-close");
  const el = h("aside", { class: "wk-info", id: `wk-info-${id}`, "aria-label": "정보", tabindex: "-1" }, sheet,
    h("section", { class: "wk-isec", "aria-labelledby": `wk-i${id}-outline` }, parts.outline, outline),
    h("section", { class: "wk-isec", "aria-labelledby": `wk-i${id}-links` }, parts.links, links,
      activity && btn("이 노트의 활동", activity, { kind: "quiet small", attrs: { "data-key": "wk-info-activity" } }),
      graph && btn("연결 보기", graph, { kind: "quiet small wk-graphbtn", attrs: { "data-key": "wk-info-graph" } })),
    h("section", { class: "wk-isec", "aria-labelledby": `wk-i${id}-props` }, parts.props, props));

  // items: [{level, text, go()}]. A long page may have thousands of headings: OUTLINE_SHOWN rows are drawn, and
  // 더 보기 draws the next ones (display only; every heading stays reachable). What was opened stays opened while
  // the text is typed in (the outline is drawn again then).
  let outlineShown = OUTLINE_SHOWN;
  function paintOutline(items) {
    if (!items.length) { outline.replaceChildren(h("p", { class: "help" }, "제목이 없습니다.")); return; }
    let least = Infinity;
    for (const item of items) least = Math.min(least, item.level);   // not Math.min(...items): a long list overflows the stack
    const row = (item) => {
      const button = h("button", { type: "button", class: "wk-outbtn", "data-key": `wk-out ${item.line ?? item.text}`,
        onclick: item.go }, item.text || "(제목 없음)");
      button.style.setProperty("--wk-lvl", String(item.level - least));
      return h("li", null, button);
    };
    const list = h("ul", { class: "wk-outl" }, items.slice(0, outlineShown).map(row));
    const left = items.length - outlineShown;
    const more = left > 0 && btn(`더 보기 (제목 ${num(left)}개 더)`, () => {
      outlineShown += OUTLINE_SHOWN;
      paintOutline(items);
      outline.querySelectorAll(".wk-outbtn")[outlineShown - OUTLINE_SHOWN]?.focus({ preventScroll: true });
    }, { kind: "quiet small", attrs: { "data-key": "wk-outline-more" } });
    outline.replaceChildren(...(more ? [list, more] : [list]));
  }

  // list: the pages that point here, [{path, title, excerpts: [{line, text, start, end}]}]; start/end (in code points)
  // are the link inside `text`.
  function paintLinks(list) {
    parts.links.textContent = list.length ? `백링크 ${num(list.length)}` : "백링크";
    if (!list.length) { links.replaceChildren(h("p", { class: "help" }, "이 문서를 가리키는 문서가 없습니다.")); return; }
    links.replaceChildren(h("ul", { class: "wk-bl" }, list.map((item) => h("li", null,
      h("button", { type: "button", class: "wk-blbtn", onclick: () => go(item.path), "data-key": `wk-bl ${item.path}` }, String(item.title || item.path)),
      (item.excerpts || []).slice(0, 3).map((line) => h("p", { class: "wk-blx" }, excerptNodes(line)))))));
  }

  // state: {page, editable, aliases, tags, sources}
  function paintProps(state) {
    const { page, editable } = state;
    const chips = (name, label, list, most, size) => {
      const input = h("input", { type: "text", class: "input", maxlength: String(size), autocomplete: "off",
        "aria-label": `${label} 추가`, placeholder: "추가하고 Enter", "data-key": `wk-prop-in ${name}`,
        onkeydown: (e) => {
          if (e.isComposing || e.keyCode === 229 || e.key !== "Enter") return;
          e.preventDefault();
          const word = input.value.trim().replace(/\s+/g, " ");
          if (!word || list.some((x) => x.toLocaleLowerCase() === word.toLocaleLowerCase()) || list.length >= most) return;
          input.value = "";
          save(name, [...list, name === "tags" ? word.replace(/^#/, "") : word]);
        } });
      return h("div", { class: "wk-prop" }, h("label", { class: "wk-plabel" }, label),
        list.length > 0 && h("ul", { class: "wk-chips", "aria-label": label }, list.map((word) => h("li", { class: "chip edge" },
          name === "tags" ? `#${word}` : word,
          editable && h("button", { type: "button", class: "chip-x", "aria-label": `${word} 삭제`, "data-key": `wk-prop-x ${name} ${word}`,
            onclick: () => save(name, list.filter((x) => x !== word)) }, icon("x"))))),
        editable && (list.length < most ? input : h("p", { class: "help" }, `${most}개까지 쓸 수 있습니다.`)));
    };
    const save = (name, next) => setProps({ aliases: name === "aliases" ? next : state.aliases, tags: name === "tags" ? next : state.tags });
    const row = (word, value, mono = false) => h("div", { class: "wk-prow" }, h("dt", null, word),
      h("dd", { class: mono ? "mono" : null, lang: mono ? "en" : null, translate: mono ? "no" : null }, value));
    props.replaceChildren(
      chips("aliases", "다른 이름", state.aliases, MAX_ALIASES, MAX_ALIAS),
      chips("tags", "태그", state.tags, MAX_TAGS, MAX_TAG),
      dueFields(page, { editable, owners: state.owners || [], set: setProps, check }) || "",
      h("dl", { class: "wk-pdl" },
        row("종류", { term: "용어", rule: "규칙", topic: "주제", source: "자료 개요", index: "목차", note: "노트" }[page.kind] || String(page.kind)),
        row("상태", stateWord(page) || "자동 목차"),
        page.updated && row("갱신", String(page.updated)),
        row("경로", `wiki/${page.path}`, true),
        row("근거", `${num(Number(state.sources) || 0)}개`)),
      history && page.kind !== "index" && btn("이전 버전", () => history(), { kind: "small", attrs: { "data-key": "wk-info-history" } }));
  }

  return { el, paintOutline, paintLinks, paintProps };
}

export const infoButton = (onclick) => btn("정보", onclick, { kind: "small", glyph: "outline",
  attrs: { "data-key": "wk-info-open", "aria-haspopup": "dialog", "aria-expanded": "false" } });
