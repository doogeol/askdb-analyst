// Find, replace and go to line in the wiki (design wiki notepad §2, §3). The term is only ever compared (indexOf on
// a case-folded copy) and put into the page through the editor's history: never a pattern, never markup. In a source
// view the hits are offsets of the text; in a rendered view they are ranges over its text nodes, shown with the CSS
// Custom Highlight API (no element is added to the page).
import { h, btn, toast, num } from "./ui.js";

export const MAX_HITS = 1000;
const MARKER = /^[ \t]*<!--[ \t]*askdb:auto\b.*-->[ \t]*$/gm;   // askdb's own lines: never found, never replaced
const TYPE_AFTER = 120;

// Lower case that keeps every offset (a few letters grow when folded).
function fold(text) {
  const low = text.toLowerCase();
  if (low.length === text.length) return low;
  let out = "";
  for (const unit of text.split("")) { const one = unit.toLowerCase(); out += one.length === 1 ? one : unit; }
  return out;
}

// {hits: [[start, end]], more}: the places of `term` in `text`, not overlapping.
export function findAll(text, term, { caseful = false, markers = false, limit = MAX_HITS } = {}) {
  const hits = [];
  if (!term) return { hits, more: false };
  const where = caseful ? text : fold(text), want = caseful ? term : fold(term);
  const skip = [];
  if (markers) for (const found of text.matchAll(MARKER)) skip.push([found.index, found.index + found[0].length]);
  let next = 0;
  for (let at = where.indexOf(want); at >= 0; at = where.indexOf(want, at + Math.max(1, want.length))) {
    const end = at + want.length;
    while (next < skip.length && skip[next][1] <= at) next++;
    if (next < skip.length && skip[next][0] < end) continue;
    if (hits.length === limit) return { hits, more: true };
    hits.push([at, end]);
  }
  return { hits, more: false };
}

// Every hit replaced, as one change over the span from the first to the last: {at, del, ins, count} or null.
export function replaceAll(text, term, word, { caseful = false } = {}) {
  const { hits } = findAll(text, term, { caseful, markers: true, limit: Infinity });
  if (!hits.length) return null;
  const from = hits[0][0], to = hits[hits.length - 1][1];
  let ins = "", at = from;
  for (const [start, end] of hits) { ins += text.slice(at, start) + word; at = end; }
  return { at: from, del: text.slice(from, to), ins, count: hits.length };
}

const BLOCK = "p, li, h1, h2, h3, h4, h5, h6, td, th, pre, blockquote, div, section";

// The text a rendered view shows, with where each piece of it is; an open block's text box stands in its place.
function shown(roots) {
  const pieces = [];
  let text = "", last = null;
  for (const root of roots) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, { acceptNode: (node) => {
      if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
      if (node.matches(".wk-editor")) return NodeFilter.FILTER_ACCEPT;
      return node.matches(".sr, [aria-hidden=true], [hidden], button.wk-block-add, .wk-tblacts, .wk-tblopen")
        ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
    } });
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const box = node.nodeType === Node.ELEMENT_NODE ? node.querySelector("textarea") : null;
      if (node.nodeType === Node.TEXT_NODE && node.parentElement.closest(".wk-editor")) continue;
      const block = box ? node : node.parentElement.closest(BLOCK);
      if (last && block !== last) text += "\n";
      last = block;
      const value = box ? box.value : node.data;
      pieces.push({ start: text.length, end: text.length + value.length, node: box ? null : node, box });
      text += value;
    }
  }
  return { text, pieces };
}

// A hit in the shown text as {range} or {box, at, to}.
function placed(pieces, [start, end]) {
  const first = pieces.find((p) => p.end > start && p.start <= start);
  const final = pieces.find((p) => p.end >= end && p.start < end);
  if (!first || !final) return null;
  if (first.box) return { box: first.box, at: start - first.start, to: Math.min(end - first.start, first.box.value.length) };
  if (final.box) return null;
  const range = document.createRange();
  range.setStart(first.node, start - first.start);
  range.setEnd(final.node, end - final.start);
  return { range };
}

const highlights = () => (typeof CSS !== "undefined" && CSS.highlights && typeof Highlight === "function" ? CSS.highlights : null);

function unmark() {
  highlights()?.delete("wk-find");
  highlights()?.delete("wk-find-now");
}

// `host`: {ed() (the editor when a source view is shown, else null), editor() (in any view), roots(), source(),
// toSource(), openAt(node), lines(), goto(n)}. The bar is one element the caller puts under the page's bar.
export function createFind({ host }) {
  let mode = "", replacing = false, hits = [], more = false, current = -1, timer = 0, wrapTimer = 0, back = null;

  const input = h("input", { type: "text", class: "input", autocomplete: "off", spellcheck: "false", "aria-label": "찾기",
    placeholder: "찾기", "data-key": "wk-find" });
  const word = h("input", { type: "text", class: "input", autocomplete: "off", spellcheck: "false", "aria-label": "바꾸기",
    placeholder: "바꾸기", "data-key": "wk-find-word" });
  const line = h("input", { type: "text", inputmode: "numeric", class: "input", autocomplete: "off", "aria-label": "줄 번호",
    "data-key": "wk-goto" });
  const count = h("span", { class: "wk-findcount", role: "status" });
  const note = h("p", { class: "wk-findnote", role: "status" });
  const caseful = h("input", { type: "checkbox", "data-key": "wk-find-case", onchange: () => search() });
  const small = (label, run, key, glyph) => btn(glyph ? null : label, run, { kind: glyph ? "quiet iconbtn small" : "small", glyph,
    attrs: glyph ? { "aria-label": label, "data-tip": label, "data-key": key } : { "data-key": key } });
  const toggle = small("바꾸기", () => open("replace"), "wk-find-replace");
  const elsewhere = small("원문에서 찾기", () => { host.toSource(); open("find"); }, "wk-find-source");
  const findRow = h("div", { class: "wk-findrow" }, input, count,
    small("이전", () => move(-1), "wk-find-prev", "up"), small("다음", () => move(1), "wk-find-next", "down"),
    h("label", { class: "check" }, caseful, h("span", null, "대/소문자 구분")), toggle,
    small("닫기", () => close(), "wk-find-close", "x"));
  const replaceRow = h("div", { class: "wk-findrow" }, word, small("바꾸기", () => replaceOne(), "wk-find-one"),
    small("모두 바꾸기", () => replaceEvery(), "wk-find-all"));
  const gotoRow = h("div", { class: "wk-findrow" }, line, small("이동", () => jump(), "wk-goto-ok"),
    small("닫기", () => close(), "wk-goto-close", "x"));
  const el = h("div", { class: "wk-findbar", role: "search", "aria-label": "문서에서 찾기", hidden: true },
    findRow, replaceRow, gotoRow, note);

  const inSource = () => !!host.ed();
  const clearLayer = () => host.editor()?.findLayer([], -1);   // whatever view shows now

  function say(value, warn = false) {
    count.textContent = value;
    count.classList.toggle("warn", warn);
  }

  function tell() {
    if (!input.value) say("");
    else if (!hits.length) say("없음", true);
    else say(`${current + 1} / ${more ? `${num(MAX_HITS)}+` : num(hits.length)}`);
    const source = !hits.length && !!input.value && !inSource()
      ? findAll(host.source(), input.value, { caseful: caseful.checked, markers: true }).hits.length : 0;
    note.replaceChildren(...(source ? [`보이는 글에는 없습니다. 원문에는 ${num(source)}곳 있습니다. `, elsewhere] : []));
    note.hidden = !source;
  }

  // The hits of what is on screen now. `near`: the offset the current one should stay close to.
  function search({ near = 0, reveal = true } = {}) {
    if (mode !== "find") return;
    const term = input.value, options = { caseful: caseful.checked };
    unmark();
    replaceRow.hidden = !replacing || !inSource();
    toggle.hidden = !replaceRow.hidden;
    if (!inSource()) clearLayer();
    if (inSource()) {
      const found = findAll(host.ed().value(), term, { ...options, markers: true });
      hits = found.hits.map(([start, end]) => ({ start, end }));
      more = found.more;
    } else {
      const { text, pieces } = shown(host.roots());
      const found = findAll(text, term, options);
      hits = found.hits.map((hit) => ({ start: hit[0], end: hit[1], ...placed(pieces, hit) })).filter((hit) => hit.range || hit.box);
      more = found.more;
    }
    current = hits.length ? Math.max(0, hits.findIndex((hit) => hit.start >= near)) : -1;
    show(reveal);
  }

  function show(reveal) {
    const hit = hits[current];
    if (inSource()) {
      const ed = host.ed();
      ed.findLayer(hits.map((item) => [item.start, item.end]), current);
      if (hit && reveal) {
        ed.box.setSelectionRange(hit.start, hit.end);
        ed.reveal(true);
      }
    } else if (hit) {
      const marks = highlights();
      if (marks) {
        marks.set("wk-find", new Highlight(...hits.filter((item) => item.range).map((item) => item.range)));
        if (hit.range) marks.set("wk-find-now", new Highlight(hit.range)); else marks.delete("wk-find-now");
      } else if (hit.range) {   // without the highlight API only the current one is shown, as the selection
        getSelection().removeAllRanges();
        getSelection().addRange(hit.range.cloneRange());
      }
      if (hit.box) hit.box.setSelectionRange(hit.at, hit.to);
      if (reveal) (hit.box || hit.range.startContainer.parentElement)?.scrollIntoView({ block: "nearest" });
    }
    tell();
  }

  function move(direction) {
    if (mode !== "find") return;
    if (!hits.length) { search(); return; }
    // the page may have been typed in or drawn again since
    const stale = inSource() ? findAll(host.ed().value(), input.value, { caseful: caseful.checked, markers: true }).hits.length !== hits.length
      : hits.some((hit) => hit.range && !hit.range.startContainer.isConnected);
    if (stale) { search({ near: hits[current]?.start || 0, reveal: false }); if (!hits.length) return; }
    const next = current + direction;
    current = (next + hits.length) % hits.length;
    show(true);
    if (next !== current) {
      say("처음부터 다시");
      clearTimeout(wrapTimer);
      wrapTimer = setTimeout(tell, 1500);
    }
  }

  function replaceOne() {
    const ed = host.ed(), hit = hits[current];
    if (!ed || ed.uploading()) return;
    if (!hit) { search(); return; }
    const value = ed.value(), selected = ed.box.selectionStart === hit.start && ed.box.selectionEnd === hit.end
      && findAll(value.slice(hit.start, hit.end), input.value, { caseful: caseful.checked }).hits.length === 1;
    if (!selected) { show(true); return; }   // Notepad's rule: it only moves to the next one first
    const end = hit.start + word.value.length;
    ed.core.applyDoc({ at: hit.start, del: value.slice(hit.start, hit.end), ins: word.value,
      before: [hit.start, hit.end], after: [end, end] });
    search({ near: end });
  }

  function replaceEvery() {
    const ed = host.ed();
    if (!ed || ed.uploading()) return;
    const op = replaceAll(ed.value(), input.value, word.value, { caseful: caseful.checked });
    if (!op) { search(); return; }
    ed.core.applyDoc({ at: op.at, del: op.del, ins: op.ins, before: [op.at, op.at + op.del.length],
      after: [op.at, op.at + op.ins.length] });
    search({ reveal: false });
    toast(`${num(op.count)}곳을 바꿨습니다`, { action: { label: "되돌리기", onclick: () => ed.core.later(() => ed.core.undo()) } });
  }

  function jump() {
    const n = Number(line.value.trim());
    const fits = Number.isInteger(n) && n >= 1 && n <= host.lines();
    line.setAttribute("aria-invalid", String(!fits));
    if (!fits) return;
    close(false);
    host.goto(n);
  }

  // mode "find", "replace" or "goto".
  function open(what, seed = "") {
    if (el.hidden) back = document.activeElement;
    replacing = what === "replace" || (what === "find" && replacing && inSource());
    mode = what === "goto" ? "goto" : "find";
    el.hidden = false;
    findRow.hidden = mode !== "find";
    replaceRow.hidden = mode !== "find" || !replacing;
    gotoRow.hidden = mode !== "goto";
    toggle.hidden = replacing;
    note.hidden = true;
    if (mode === "goto") {
      unmark();
      clearLayer();
      line.value = "";
      line.removeAttribute("aria-invalid");
      line.setAttribute("placeholder", `줄 번호 (1–${host.lines()})`);
      line.focus();
      return;
    }
    if (seed) input.value = seed;
    (what === "replace" && input.value ? word : input).focus();
    if (what !== "replace" || !input.value) input.select();
    search({ near: inSource() ? host.ed().box.selectionStart : 0, reveal: !!input.value });
  }

  function close(refocus = true) {
    if (el.hidden) return;
    clearTimeout(timer);
    clearTimeout(wrapTimer);
    unmark();
    clearLayer();
    const hit = hits[current];
    el.hidden = true;
    mode = "";
    replacing = false;
    hits = [];
    current = -1;
    if (!refocus) return;
    const ed = host.ed();
    if (ed) {
      ed.box.focus({ preventScroll: true });
      if (hit) ed.box.setSelectionRange(hit.start, hit.end);
    } else if (back?.isConnected) back.focus({ preventScroll: true });
  }

  let composing = false;
  const typed = () => {
    clearTimeout(timer);
    if (!composing) timer = setTimeout(() => search(), TYPE_AFTER);
  };
  input.addEventListener("compositionstart", () => { composing = true; });
  input.addEventListener("compositionend", () => { composing = false; typed(); });
  input.addEventListener("input", typed);
  el.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;   // a composition's Enter never moves
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); return; }
    if (e.key !== "Enter" || e.target.tagName !== "INPUT" || e.target === caseful) return;
    e.preventDefault();
    if (e.target === line) jump();
    else if (e.target === word) replaceOne();
    else if ((e.ctrlKey || e.metaKey) && !inSource()) {
      const at = hits[current]?.range?.startContainer.parentElement;
      if (at) { close(false); host.openAt(at); }
    } else move(e.shiftKey ? -1 : 1);
  });

  return {
    el,
    open,
    close: () => close(false),
    isOpen: () => !el.hidden,
    hasFocus: (node) => node === input,
    next: (direction) => { if (el.hidden) open("find"); else move(direction); },
    // After the page or its text was drawn or changed: the same search, near where it was.
    refresh() { if (mode === "find" && !el.hidden) search({ near: hits[current]?.start || 0, reveal: false }); },
  };
}
