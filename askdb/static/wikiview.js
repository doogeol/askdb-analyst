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
export const MIN_WIDTH = 40, MAX_WIDTH = 1200;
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
  if (!target || target.length > 300 || SCHEME.test(target) || !/\.md$/i.test(target)) return null;
  const parts = String(rel).split("/").slice(0, -1);
  for (const part of target.split("/")) {
    if (part === "..") { if (!parts.length) return null; parts.pop(); } else if (part !== "." && part !== "") parts.push(part);
  }
  const path = parts.join("/").normalize("NFC");
  return known.has(path) ? path : null;
}

// What a heading says, for matching `[[page#heading]]`.
const headingKey = (text) => linkKey(String(text).replace(/\s+#+\s*$/, ""));

// Scrolls to the heading named `text` inside `root` (the drawn page); true when there is one.
export function scrollToHeading(root, text) {
  if (!root) return false;
  const want = headingKey(text);
  for (const node of root.querySelectorAll("h1, h2, h3, h4")) {
    if (headingKey(node.textContent) !== want) continue;
    node.scrollIntoView({ block: "start", behavior: calm() });
    return true;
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
  const el = h("div", { class: "wk-preview wk-prose", role: "region", "aria-label": "미리보기", tabindex: "0", "data-scroll": "wk-preview" });
  let timer = 0, held = null, line = 0, movedAt = 0;

  function paint(text) {
    held = null;
    const top = el.scrollTop;
    el.replaceChildren(render(text));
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
      timer = setTimeout(() => { if (pressed) return; paint(text); }, text.length > 20000 ? 400 : 150);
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
let infoSeq = 0;

// The pane: 개요, 백링크, 속성. wiki.js gives `setProps({aliases, tags}) -> Promise` and `go(path)`.
export function createInfo({ setProps, go, close, history, check, graph }) {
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
      graph && btn("연결 보기", graph, { kind: "quiet small wk-graphbtn", attrs: { "data-key": "wk-info-graph" } })),
    h("section", { class: "wk-isec", "aria-labelledby": `wk-i${id}-props` }, parts.props, props));

  // items: [{level, text, go()}]
  function paintOutline(items) {
    if (!items.length) { outline.replaceChildren(h("p", { class: "help" }, "제목이 없습니다.")); return; }
    const least = Math.min(...items.map((item) => item.level));
    outline.replaceChildren(h("ul", { class: "wk-outl" }, items.map((item) => {
      const row = h("button", { type: "button", class: "wk-outbtn", "data-key": `wk-out ${item.line ?? item.text}`,
        onclick: item.go }, item.text || "(제목 없음)");
      row.style.setProperty("--wk-lvl", String(item.level - least));
      return h("li", null, row);
    })));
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
