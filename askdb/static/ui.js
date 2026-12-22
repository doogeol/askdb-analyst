// Shared building blocks. Everything from the server reaches the page as text nodes or
// attributes, never as markup.
import { isColouring, tokens } from "./code.js";
import { checkIn } from "./tableqa.js";

let app = null;

export function h(tag, attrs, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) element.addEventListener(key.slice(2), value);
    else element.setAttribute(key, value === true ? "" : value);
  }
  element.append(...list(children));
  return element;
}

const list = (children) => children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false && c !== "");

export function icon(name, cls) {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", cls ? `icon ${cls}` : "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(NS, "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

const byKey = (root, key) => root.querySelector(`[data-key="${CSS.escape(key)}"]`);

// Repaints `node` without losing the keyboard position: the focused element is found again by data-key.
export function fill(node, ...children) {
  const active = document.activeElement;
  const key = active && node.contains(active) ? active.getAttribute("data-key") : null;
  const scrolls = [...node.querySelectorAll("[data-scroll]")].map((e) => [e.getAttribute("data-scroll"), e.scrollTop, e.scrollLeft]);
  node.replaceChildren(...list(children));
  for (const [name, top, left] of scrolls) {
    const found = node.querySelector(`[data-scroll="${CSS.escape(name)}"]`);
    if (found) Object.assign(found, { scrollTop: top, scrollLeft: left });
  }
  if (key) byKey(node, key)?.focus({ preventScroll: true });
}

// --- buttons ------------------------------------------------------------------------------------

// Runs one request for a button: disabled with a spinner until it is back.
export async function busy(button, work) {
  if (button.disabled) return undefined;
  const spin = h("span", { class: "spin", "aria-hidden": "true" });
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.prepend(spin);
  try {
    return await work();
  } finally {
    spin.remove();
    button.disabled = false;
    button.removeAttribute("aria-busy");
  }
}

// `menu: true` marks a button that opens a menu or a list: aria-haspopup and the 14 px chevron
// (`menu: "listbox"` names the other kind).
export function btn(label, onclick, options = {}) {
  const { kind = "", glyph, attrs = {}, menu = false } = options;
  return h("button", { type: "button", class: `btn ${kind}`.trim(), onclick,
    "aria-haspopup": menu ? (menu === true ? "menu" : menu) : null, ...attrs },
  glyph && icon(glyph), label, menu && icon("chev-down", "chev"));
}

// An on/off setting: role=switch with the state in words (켜짐/꺼짐), so that colour is not the only cue.
// onchange(next, element) may return a promise; if it (or the call) fails, the switch goes back.
// The element has `.checked` (get/set) and `.setChecked(value)`.
let switchSeq = 0;
export function switchControl({ label, checked = false, onchange, key, disabled = false, describedby } = {}) {
  const labelId = `sw${++switchSeq}`;
  const state = h("span", { class: "switch-state", "aria-hidden": "true" });
  const button = h("button", { type: "button", class: "switch", role: "switch", "aria-checked": "false",
    "aria-labelledby": labelId, "aria-describedby": describedby || null, "data-key": key || null, disabled: disabled || null,
    onclick: async () => {
      if (button.getAttribute("aria-busy") === "true") return;
      const next = !button.checked;
      button.setChecked(next);
      try {
        const work = onchange?.(next, button);
        if (work && typeof work.then === "function") {
          button.setAttribute("aria-busy", "true");
          await work;
        }
      } catch (error) {
        button.setChecked(!next);
        app?.fail?.(error);
      } finally {
        button.removeAttribute("aria-busy");
      }
    } },
  h("span", { class: "switch-label", id: labelId }, label), state,
  h("span", { class: "switch-track", "aria-hidden": "true" }, h("span", { class: "switch-thumb" })));
  button.setChecked = (value) => {
    button.setAttribute("aria-checked", String(!!value));
    state.textContent = value ? "켜짐" : "꺼짐";
  };
  Object.defineProperty(button, "checked", { get: () => button.getAttribute("aria-checked") === "true",
    set: (value) => button.setChecked(value) });
  button.setChecked(checked);
  return button;
}

// A search field: icon on the left, a clear button once there is text. Esc clears, then (when empty)
// blurs; `escape: false` leaves Esc to the caller (a popover closes on it). Returns the box; `box.input`
// is the field. oninput(value) runs on every change (not during IME composition's intermediate keys).
export function searchBox({ label = "검색", placeholder = "", value = "", oninput, key, escape = true, attrs = {} } = {}) {
  const input = h("input", { type: "text", autocomplete: "off", spellcheck: "false", "aria-label": label,
    placeholder, value, "data-key": key || null, ...attrs });
  const clear = h("button", { type: "button", class: "btn quiet iconbtn small clear", "aria-label": "지우기", tabindex: "-1",
    hidden: !value, onclick: () => { input.value = ""; sync(); input.focus(); } }, icon("x"));
  const sync = () => { clear.hidden = !input.value; oninput?.(input.value); };
  input.addEventListener("input", sync);
  if (escape) {
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.isComposing) return;
      if (input.value) { e.preventDefault(); e.stopPropagation(); input.value = ""; sync(); } else input.blur();
    });
  }
  const box = h("div", { class: "search" }, icon("search", "s16"), input, clear);
  box.input = input;
  return box;
}

// The row of a stepped dialog: ["주소와 인증", "범위", "확인"], current index (0-based); earlier steps are done.
export const stepper = (steps, current) => h("ol", { class: "stepper", "aria-label": "단계" },
  steps.map((name, i) => h("li", { class: i < current ? "done" : null, "aria-current": i === current ? "step" : null },
    h("span", { class: "step-no" }, i < current ? icon("tick") : String(i + 1)),
    h("span", null, name, i < current && h("span", { class: "sr" }, " (완료)")))));

// The summary of a <details>: the 14 px chevron symbol turns when it opens (no ▸ ▾ text glyphs).
export const summary = (label, attrs = {}) => h("summary", attrs, icon("chev-down", "chev"), label);

// --- messages -----------------------------------------------------------------------------------

const GLYPH = { info: "info", warn: "warn", crit: "warn", good: "tick" };

export function callout(kind, content, options = {}) {
  const { head, action, glyph = GLYPH[kind], role = kind === "crit" ? "alert" : null } = options;
  return h("div", { class: `callout ${kind}`, role },
    glyph && icon(glyph),
    h("div", { class: "body" }, head && h("p", { class: "head" }, head), content),
    action);
}

export const errorCallout = (error, head) => callout("crit", [
  h("p", { class: "message" }, error.message || String(error)),
  error.snippet && codeBlock(error.snippet),
], { head });

// At most three at once, role=status (the #toasts live region). 4 s; 8 s with an `action`
// ({label, onclick}); the toast stays while the pointer or the keyboard is on it.
export function toast(message, options = {}) {
  const { action, ms = action ? 8000 : 4000 } = options;
  const box = document.getElementById("toasts");
  let timer = null, held = false;
  const item = h("div", { class: "toast" }, h("span", null, message),
    action && btn(action.label, () => { item.remove(); action.onclick?.(); }, { kind: "quiet small" }));
  const arm = () => { clearTimeout(timer); timer = setTimeout(() => { if (!held) item.remove(); }, ms); };
  const hold = (on) => () => { held = on; if (!on) arm(); };
  item.addEventListener("pointerenter", hold(true));
  item.addEventListener("pointerleave", hold(false));
  item.addEventListener("focusin", hold(true));
  item.addEventListener("focusout", hold(false));
  box.append(item);
  while (box.children.length > 3) box.firstChild.remove();
  arm();
}

// A failure text of webrender ends in this phrase (askdb/webrender.py); `withDiagnosis` puts a button behind it
// that opens 설정 › 실시간 웹 and runs the browser diagnosis (app.openBrowserCheck, set by settings.js).
export const DIAGNOSIS = "설정 › 실시간 웹 › 브라우저 진단";
export function withDiagnosis(text) {
  const whole = String(text ?? ""), at = whole.indexOf(DIAGNOSIS);
  if (at < 0) return whole;
  const end = at + DIAGNOSIS.length;
  return [whole.slice(0, end), btn("진단 실행", () => app?.openBrowserCheck?.(),
    { kind: "quiet small", attrs: { "data-key": "run-browser-check" } }), whole.slice(end)];
}

export async function copyText(text, source, done = "복사했습니다") {
  try {
    await navigator.clipboard.writeText(text);
    toast(done);
    return true;
  } catch {
    if (source?.isConnected) {
      const range = document.createRange();
      range.selectNodeContents(source);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      if (!source.nextElementSibling?.matches(".copy-error")) {
        source.after(h("p", { class: "error copy-error", role: "alert" },
          "복사하지 못했습니다. 선택된 글자를 직접 복사하세요."));
      }
    } else {
      toast("복사하지 못했습니다. 글자를 선택해 복사하세요.");
    }
    return false;
  }
}

// Copies `text`; where the browser has no clipboard for this page (plain http, a refusal) the text is
// shown in a dialog, selected, to copy by hand. `title` names that dialog.
export async function copyOrShow(text, done = "복사했습니다", title = "복사할 내용") {
  try {
    await navigator.clipboard.writeText(text);
    toast(done);
    return true;
  } catch {
    const area = h("textarea", { class: "input copy-area", readonly: true, rows: "12", spellcheck: "false",
      "aria-label": title, "data-key": "copy-area" }, text);
    const dialog = openDialog({
      title,
      body: [h("p", { class: "help" }, "이 브라우저에서는 자동으로 복사할 수 없습니다. 아래 글을 선택해서 복사하세요."), area],
      footer: [btn("닫기", () => dialog.close(), { attrs: { "data-key": "copy-close" } })],
    });
    area.focus();
    area.select();
    return false;
  }
}

// A file the server makes: fetched first, so that a refusal is shown as a message and not saved as a file.
export async function downloadFrom(href, fallback = "askdb") {
  let response;
  try {
    response = await fetch(href);
  } catch {
    toast("서버에 연결하지 못했습니다");
    return false;
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    toast(data.error || `내려받지 못했습니다 (HTTP ${response.status})`);
    return false;
  }
  const named = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") || "");
  let file = fallback;
  try { file = named ? decodeURIComponent(named[1]) : fallback; } catch { /* keep the fallback */ }
  const blobUrl = URL.createObjectURL(await response.blob());
  const link = h("a", { href: blobUrl, download: file, hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  return true;
}

export const copyButton = (text, source, key, label = "복사") =>
  btn(label, (e) => copyText(text, source || e.currentTarget.previousElementSibling), {
    kind: "quiet small", glyph: "copy", attrs: { "data-key": key },
  });

const unfolded = new Set();  // keys of long code blocks the reader has opened
const FOLD = 24;
const LAZY = 20000;  // characters from which colour is put on after the text is shown

// Highlighted with code.js when `lang` is given. `cls: "pre"` keeps long lines unwrapped.
export function codeBlock(text, options = {}) {
  const { key, lang = "", cls = "" } = options;
  const source = String(text ?? "");
  const pre = h("pre", { class: `code ${lang ? "" : "wrap"} ${cls}`.replace(/\s+/g, " ").trim(),
    lang: "en", translate: "no", tabindex: "0", role: "region", "aria-label": "코드" });
  const box = h("div", { class: "codebox" });
  const note = h("p", { class: "codenote", hidden: true });
  // Colour is only paint: the text is the source, so copying never takes markup. A long text is shown plain
  // first and coloured a moment later, so the page never waits for it.
  const paint = () => {
    const parts = tokens(lang, source);
    pre.replaceChildren(...parts.map(([name, part]) => (name ? h("span", { class: name }, part) : part)));
    if (parts.partial) { note.textContent = `처음 ${num(parts.partial)}줄만 색을 입혔습니다.`; note.hidden = false; }
  };
  if (!lang || !isColouring()) pre.append(source);
  else if (source.length > LAZY) { pre.append(source); setTimeout(paint, 0); }
  else paint();
  let more = null;
  if (source.replace(/\n$/, "").split("\n").length > FOLD) {
    const set = (open) => {
      box.classList.toggle("open", open);
      more.textContent = open ? "접기" : "펼치기";
      more.setAttribute("aria-expanded", String(open));
    };
    more = btn("펼치기", () => {
      const open = !box.classList.contains("open");
      if (key) unfolded[open ? "add" : "delete"](key);
      set(open);
    }, { kind: "quiet small", attrs: { "data-key": key ? `${key}-more` : null } });
    set(!!key && unfolded.has(key));
  }
  // 줄바꿈: wrap long lines or scroll them (the box starts as the caller asked: plain text wraps, code scrolls)
  const wrapped = () => pre.classList.contains("wrap") && !pre.classList.contains("pre");
  const wrapper = btn("줄바꿈", () => {
    const on = !wrapped();
    pre.classList.toggle("wrap", on);
    pre.classList.toggle("pre", !on);
    wrapper.setAttribute("aria-pressed", String(on));
  }, { kind: "quiet small", attrs: { "aria-pressed": String(wrapped()), "data-key": key ? `${key}-wrap` : null } });
  box.append(h("div", { class: "codehead" }, h("span", { class: "codelang" }, lang), more, wrapper, copyButton(source, pre, key)), pre, note);
  return box;
}

// Highlighted lines, one list of nodes per line. The lines are read as one text, so a string or a
// comment that runs over several of them keeps its colour. No `lang`: plain.
export function tokenLines(lang, lines) {
  if (!lang) return lines.map((line) => [line]);
  const out = [[]];
  for (const [name, part] of tokens(lang, lines.join("\n"))) {
    part.split("\n").forEach((piece, i) => {
      if (i) out.push([]);
      if (piece) out[out.length - 1].push(name ? h("span", { class: name }, piece) : piece);
    });
  }
  while (out.length < lines.length) out.push([]);
  return out;
}

// Numbered lines: a grid of number and code cells. `from`: the number of the first line.
// `mark`: {a, b, label} highlights lines a..b (by their numbers); the first highlighted number cell
// carries data-mark, so a caller can scroll to it.
export function lineBlock(lines, { from = 1, lang = "", mark = null } = {}) {
  const box = h("div", { class: "lineblock", lang: "en", translate: "no", tabindex: "0", role: "region", "aria-label": "코드" });
  let marked = false;
  tokenLines(lang, lines).forEach((parts, i) => {
    const number = from + i;
    const inside = !!mark && number >= mark.a && number <= mark.b;
    const first = inside && !marked;
    if (first) {
      marked = true;
      if (mark.label) box.append(h("span", { class: "lb-label", lang: "ko" }, mark.label));
    }
    box.append(h("span", { class: inside ? "lb-no mark" : "lb-no", "data-mark": first ? "" : null }, String(number)),
      // an empty cell would be left out of a copied selection
      h("span", { class: inside ? "lb-code mark" : "lb-code" }, parts.some(Boolean) ? parts : "\n"));
  });
  return box;
}

export const skeleton = () => h("div", { class: "stack", "aria-busy": "true" },
  h("span", { class: "sr" }, "불러오는 중"),
  h("div", { class: "skel w40" }), h("div", { class: "skel tall" }), h("div", { class: "skel w80" }), h("div", { class: "skel w60" }));

export function emptyState({ glyph, title, text, actions, extra }) {
  return h("div", { class: "empty" },
    glyph && h("div", { class: "badge-icon" }, icon(glyph)),
    h("h2", null, title),
    text && h("p", null, text),
    extra,
    actions && h("div", { class: "row" }, actions));
}

// --- dialog -------------------------------------------------------------------------------------

let opened = 0;

// One dialog element for the whole app. Returns { close, setError, body, form }.
// `wide`: the 760 px variant (평가, connector steps). `cls`: a class of its own while it is open. `guard()`: asked
// when × or the browser's Esc would close it; false keeps it open.
export function openDialog({ title, body, footer, onSubmit, onClose, wide = false, cls = "", guard = null }) {
  closeMenu(false);
  closePopover(false);
  const dialog = document.getElementById("dlg");
  if (dialog.open) dialog.close();
  dialog.classList.toggle("wide", !!wide);
  if (dialog.dataset.cls) dialog.classList.remove(dialog.dataset.cls);
  dialog.dataset.cls = cls;
  if (cls) dialog.classList.add(cls);
  const turn = ++opened;
  const opener = document.activeElement;
  const openerKey = opener?.getAttribute?.("data-key");
  const problem = h("div", { class: "dlg-error" });
  const content = h("div", { class: "dlg-body", tabindex: "0", role: "region", "aria-labelledby": "dlg-title", "data-keyscroll": "" }, body);
  const form = h("form", { novalidate: true },
    h("header", null, h("h2", { id: "dlg-title" }, title),
      btn(null, () => { if (!guard || guard()) dialog.close(); }, { kind: "quiet iconbtn", glyph: "x", attrs: { "aria-label": "닫기" } })),
    content,
    problem,  // outside the scrolling part: a refusal is never out of sight
    footer && h("footer", null, footer));
  form.addEventListener("submit", (e) => { e.preventDefault(); onSubmit?.(e); });
  fill(dialog, form);
  // The rule above the footer shows only while the body scrolls.
  const rule = form.querySelector("footer");
  const watch = rule && typeof ResizeObserver === "function"
    ? new ResizeObserver(() => requestAnimationFrame(() => {
      // The footer's border and padding resize the observed body. Write outside the observer delivery.
      if (content.isConnected) rule.classList.toggle("rule", content.scrollHeight > content.clientHeight + 1);
    })) : null;
  watch?.observe(content);
  const held = (e) => { if (guard && !guard()) e.preventDefault(); };
  dialog.addEventListener("cancel", held);
  // `close` is fired later, as a task: the event of the dialog this one replaced (opened from inside it)
  // arrives once this one is already open, and is not this one's.
  const closed = () => {
    if (turn === opened && dialog.open) return;
    dialog.removeEventListener("close", closed);
    dialog.removeEventListener("cancel", held);
    if (turn === opened && cls) dialog.classList.remove(cls);
    watch?.disconnect();
    onClose?.();
    if (turn !== opened) return;  // another dialog took over: it keeps the focus
    // Native close already restored focus. A new target chosen before this queued event wins.
    const active = document.activeElement;
    if (active && active !== document.body && !dialog.contains(active)) return;
    const back = opener?.isConnected && opener !== document.body ? opener : openerKey && byKey(document, openerKey);
    back?.focus({ preventScroll: true });
  };
  dialog.addEventListener("close", closed);
  dialog.showModal();
  // Focus goes to the first field (a confirmation names its own safe button with autofocus); not on a phone,
  // where a field would raise the keyboard over the sheet.
  if (!inAppMode() && !dialog.querySelector("[autofocus]")) {
    content.querySelector("input:not([type=hidden],[type=checkbox],[type=radio],[disabled]),select:not([disabled]),textarea:not([disabled])")?.focus({ preventScroll: true });
  }
  return {
    form, body: content,
    close: () => { if (turn === opened) dialog.close(); },
    setError: (error) => fill(problem, error && errorCallout(error)),
  };
}

export function confirmDialog({ title, text, ok, danger }) {
  return new Promise((resolve) => {
    let answer = false;
    const yes = h("button", { type: "submit", class: `btn ${danger ? "danger" : "primary"}` }, ok);
    const dialog = openDialog({
      title,
      body: h("p", null, text),
      footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }), yes],
      onSubmit: () => { answer = true; dialog.close(); },
      onClose: () => resolve(answer),
    });
  });
}

// --- formatting ---------------------------------------------------------------------------------

// A count or a size as people read it ("1,234"). It never throws: a value the server left out (undefined, null), NaN,
// Infinity or text that is not a number shows "—" (a missing count once broke the whole 자료 list and every dialog
// that repainted it). Every number on screen goes through here: tests/test_static_numfmt.py refuses a raw toLocaleString.
export function num(value, digits = 10) {
  const n = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
  if (typeof n === "bigint") return n.toLocaleString("ko-KR");
  const most = Number.isInteger(digits) && digits >= 0 && digits <= 20 ? digits : 10;
  return typeof n === "number" && Number.isFinite(n) ? n.toLocaleString("ko-KR", { maximumFractionDigits: most }) : "—";
}

// 12,345 -> "1.2만", 980 -> "980", 1,000,000 -> "100만", 1,048,576 -> "104.9만", 250,000,000 -> "2.5억".
export function koreanCount(value) {
  const n = Math.max(0, Math.round(Number(value) || 0));
  const unit = (size, word) => `${num(Math.round((n / size) * 10) / 10)}${word}`;
  if (n >= 1e8) return unit(1e8, "억");
  if (n >= 1e4) return unit(1e4, "만");
  return num(n);
}

// A model's context window (the server's W: tokens, source, label, note, confidence): "20만 토큰" and where it came from.
export const UNKNOWN_WINDOW = "알 수 없음 — 직접 입력할 수 있습니다";
export const windowTokens = (w) => (w?.tokens > 0 ? `${koreanCount(w.tokens)} 토큰` : "");
export function windowSource(w) {
  if (!w) return "";
  if (w.source === "hint") return /사용자 확인/.test(`${w.confidence || ""} ${w.label || ""}`) ? "사용자 확인" : "추정 · 내장 힌트";
  return w.label || "";
}
export function windowChip(w, prefix = "") {
  if (!(w?.tokens > 0)) return null;
  const said = [windowSource(w), w.note].filter(Boolean).join(" · ");
  return h("span", { class: `chip win-chip win-${w.source || "unknown"}`, title: said || null,
    "aria-label": `${prefix}${windowTokens(w)}${said ? ` (${said})` : ""}` }, `${prefix}${windowTokens(w)}`);
}

export const bytes = (n) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB`
  : n < 1073741824 ? `${(n / 1048576).toFixed(1)} MB` : `${(n / 1073741824).toFixed(1)} GB`);

export function cellText(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return num(value);
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

const clock = new Intl.DateTimeFormat("ko-KR", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const day = new Intl.DateTimeFormat("ko-KR", { month: "long", day: "numeric" });

export function when(iso) {
  if (!iso) return "";
  const date = new Date(iso), now = new Date();
  if (Number.isNaN(date.getTime())) return String(iso);
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const same = (a, b) => a.toDateString() === b.toDateString();
  const prefix = same(date, now) ? "오늘" : same(date, yesterday) ? "어제" : day.format(date);
  return `${prefix} ${clock.format(date)}`;
}

export function duration(iso) {
  const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000)) || 0;
  return seconds < 60 ? `${seconds}초` : `${Math.floor(seconds / 60)}분 ${seconds % 60}초`;
}

export function seconds(n) {
  const total = Math.max(0, Math.round(Number(n) || 0));
  if (total < 60) return `${total}초`;
  return total % 60 ? `${Math.floor(total / 60)}분 ${total % 60}초` : `${total / 60}분`;
}

// A search snippet with its match marked.
export const mark = (before, match, after) => [before, h("mark", null, match), after];

// --- tables, copy and download ------------------------------------------------------------------

// A cell that a spreadsheet would read as a formula gets a leading quote (data comes from files and sites).
const guard = (text) => (/^[\t\r\n]|^[\s\u3000]*[=+\-@\uff1d\uff0b\uff0d\uff20]/.test(text) ? `'${text}` : text);
const plain = (value, shape = (text) => text) =>
  typeof value === "number" ? String(value) : guard(shape(cellText(value)));

export const toTsv = (result) => [result.columns, ...result.rows]
  .map((row) => row.map((v) => plain(v, (text) => text.replace(/[\t\r\n]+/g, " "))).join("\t")).join("\n");

const quoted = (value) => {
  const text = plain(value);
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

export const toCsv = (result) => "\uFEFF" + [result.columns, ...result.rows]
  .map((row) => row.map((v) => quoted(v)).join(",")).join("\r\n") + "\r\n";

export function downloadCsv(result, name) {
  const file = `${name.slice(0, 30).replace(/[\\/:*?"<>|\u0000-\u001f]+/g, " ").trim() || "askdb"}.csv`;
  const url = URL.createObjectURL(new Blob([toCsv(result)], { type: "text/csv;charset=utf-8" }));
  const link = h("a", { href: url, download: file, hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  if (result.truncated) toast(`처음 ${num(result.rows.length)}행까지만 담았습니다`);
}

export const copyTable = (result) => copyText(toTsv(result), null,
  result.truncated ? `표를 복사했습니다 (${num(result.rows.length)}행까지)` : "표를 복사했습니다");

// `excel`: the address of the server's xlsx of this table; given only where the server keeps the table
// and has XlsxWriter.
export const tableButtons = (result, name, key, excel = null) => [
  btn("표 복사", () => copyTable(result), { kind: "quiet small", glyph: "copy", attrs: { "data-key": `${key}-copy` } }),
  btn("CSV", () => downloadCsv(result, name), { kind: "quiet small", glyph: "down", attrs: { "data-key": `${key}-csv` } }),
  excel && btn("엑셀", () => downloadFrom(excel, "askdb.xlsx"),
    { kind: "quiet small", glyph: "down", attrs: { "data-key": `${key}-xlsx` } }),
];

const numericColumns = (result) => result.columns.map((_, i) => result.rows.some((row) => typeof row[i] === "number")
  && result.rows.every((row) => row[i] === null || typeof row[i] === "number"));
const rowNode = (row, numeric) => h("tr", null, row.map((v, i) =>
  h("td", { class: numeric[i] ? "n" : typeof v === "string" && v.length > 32 ? "wrap" : null },
    v === null || v === undefined ? h("span", { class: "null" }, "–") : cellText(v))));

function tableOf(result, rows, numeric = numericColumns(result)) {
  return h("table", null,
    h("thead", null, h("tr", null, result.columns.map((c, i) => h("th", { class: numeric[i] ? "n" : null, scope: "col" }, c)))),
    h("tbody", null, rows.map((row) => rowNode(row, numeric))));
}

const ROW_STEP = 500;  // rows drawn per task when every row of a long table is shown
const later = (work) => (typeof requestIdleCallback === "function" ? requestIdleCallback(work, { timeout: 200 })
  : setTimeout(work, 0));

// `first`: show that many rows, with a button for the rest. `card: false`: no card (a table in an answer);
// `caption`: the line above it ("표 1. …"); `actions`: nodes at the right of the foot (tableButtons(...)).
export function dataTable(result, { label, first, key, footer = true, card = true, caption, actions } = {}) {
  const box = h("div", { class: card ? "card tablecard" : "tablecard" });
  let all = false, drawing = 0;
  // `now`: every row at once (paper); otherwise a long table gets its rows in steps of ROW_STEP, all of them.
  const paint = (now = false) => {
    const short = first && !all && result.rows.length > first;
    const count = result.truncated ? `${num(result.rows.length)}행까지만 표시합니다` : `${num(result.rows.length)}행`;
    const more = first && result.rows.length > first;
    const rows = short ? result.rows.slice(0, first) : result.rows;
    const numeric = numericColumns(result);
    const stepped = !now && rows.length > ROW_STEP;
    const table = tableOf(result, stepped ? rows.slice(0, ROW_STEP) : rows, numeric);
    const run = ++drawing;
    if (stepped) {
      const body = table.tBodies[0];
      let at = ROW_STEP;
      const step = () => {
        if (run !== drawing) return;  // folded or drawn again meanwhile
        body.append(...rows.slice(at, at + ROW_STEP).map((row) => rowNode(row, numeric)));
        at += ROW_STEP;
        if (at < rows.length) later(step);
      };
      later(step);
    }
    fill(box,
      caption && h("div", { class: "tablecap" }, caption),
      h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": label || "결과 표", "data-scroll": key },
        table),
      (footer || more || actions) && h("div", { class: "tablefoot" }, h("span", null, count),
        (more || actions) && h("div", { class: "tablefoot-actions" },
          more && btn(short ? `전체 ${num(result.rows.length)}행 보기` : "접기",
            () => { all = !all; paint(); }, { kind: "quiet small", attrs: { "data-key": `${key}-all` } }),
          actions)));
    checkIn(box);   // the layout gate (tableqa.js)
  };
  paint();
  // Paper has every row: shows all of them and gives back how to fold them again.
  box.unfold = () => {
    if (all || !first || result.rows.length <= first) {
      if (result.rows.length > ROW_STEP) paint(true);  // rows still coming in steps are all on paper
      return () => {};
    }
    all = true;
    paint(true);
    return () => { all = false; paint(); };
  };
  return box;
}

// --- the shell: view heading, menu, tooltip, splitter -------------------------------------------

const root = () => document.documentElement;
const inAppMode = () => root().getAttribute("data-mode") === "app";

// The app object for modules that app.js does not set up itself (picker.js reads the status through it).
export const currentApp = () => app;

export function setApp(given) {
  app = given;
  document.getElementById("tip")?.setAttribute("role", "tooltip");
  tooltips();
}

export function iconButton(iconName, label, onclick, options = {}) {
  const { tip = label, cls = "" } = options;
  return h("button", { type: "button", class: `btn quiet iconbtn ${cls}`.trim(), "aria-label": label,
    "data-tip": tip || null, onclick }, icon(iconName));
}

// One heading for every view. Which parts show (drawer button, panel button, project line,
// crumbs) is decided by CSS from the mode, so a heading built once stays right when it changes.
export function viewhead({ title = "", crumbs = [], actions = [], menu = null, titleEdit = null } = {}) {
  const heading = h("h1", { title }, title);
  const keyed = (button, key) => { button.setAttribute("data-key", key); return button; };
  const header = h("header", { class: "viewhead" },
    keyed(iconButton("menu", "대화 목록 열기 (서랍)", () => app.openDrawer(), { cls: "vh-menu", tip: null }), "vh-drawer"),
    h("div", { class: "vh-title" },
      h("div", { class: "vh-line" },
        crumbs.length > 0 && [h("span", { class: "vh-crumbs", title: crumbs.join(" › ") }, h("bdi", { dir: "ltr" }, crumbs.join(" › "))),
          h("span", { class: "vh-sep", "aria-hidden": "true" }, "›")],
        heading),
      h("span", { class: "vh-project" }, app?.state.id || "")),
    h("div", { class: "actions" }, actions),
    menu && keyed(iconButton("more", "더 보기",
      (e) => openMenu(e.currentTarget, typeof menu === "function" ? menu() : menu), { cls: "vh-more" }), "vh-more"));

  header.editTitle = () => {};
  if (!titleEdit) return header;

  const edit = () => {
    if (header.classList.contains("editing")) return;
    const input = h("input", { type: "text", class: "vh-input", value: title, maxlength: "80", "aria-label": "대화 이름" });
    let done = false;
    const finish = (save, refocus) => {
      if (done) return;
      done = true;
      const value = input.value.trim();
      header.classList.remove("editing");
      input.replaceWith(heading);
      if (refocus) heading.focus();
      if (!save || !value || value === title) return;
      heading.textContent = value;
      Promise.resolve().then(() => titleEdit(value)).catch((error) => {
        heading.textContent = title;
        app?.fail(error);
      });
    };
    input.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key !== "Enter" && e.key !== "Escape") return;
      e.preventDefault();
      finish(e.key === "Enter", true);
    });
    input.addEventListener("blur", () => finish(true, false));
    header.classList.add("editing");
    heading.replaceWith(input);
    input.focus();
    input.select();
  };
  heading.setAttribute("tabindex", "0");
  heading.setAttribute("data-key", "vh-title");
  heading.classList.add("editable");
  heading.addEventListener("dblclick", edit);
  heading.addEventListener("keydown", (e) => {
    if (e.key === "F2" || e.key === "Enter") { e.preventDefault(); edit(); }
  });
  header.editTitle = edit;
  return header;
}

let menuOpen = null;  // { anchor, key, at, off }

// A menu or a popover is open: Esc belongs to it first (design 10.4).
export const floatingOpen = () => !!menuOpen || !!popOpen;

export function closeMenu(refocus = true) {
  const state = menuOpen;
  if (!state) return;
  menuOpen = null;
  state.off.abort();
  const box = document.getElementById("menu");
  box.hidden = true;
  box.replaceChildren();
  document.body.append(box);
  state.anchor.setAttribute?.("aria-expanded", "false");
  if (!state.popup) state.anchor.removeAttribute?.("aria-expanded");
  if (!refocus) return;
  const back = state.anchor.isConnected ? state.anchor : state.key && byKey(document, state.key);
  back?.focus({ preventScroll: true });
}

// Typeahead over labelled rows: letters typed within 700 ms make one prefix; one letter repeated walks
// through the rows that start with it. labels() -> strings; find(key, from) -> index or -1.
function typeahead(labels) {
  let text = "", timer = null;
  return (key, from) => {
    clearTimeout(timer);
    timer = setTimeout(() => { text = ""; }, 700);
    text += key.toLocaleLowerCase();
    const rows = labels().map((label) => label.toLocaleLowerCase());
    const same = [...text].every((c) => c === text[0]);
    const prefix = same ? text[0] : text;
    const start = prefix.length === 1 ? from + 1 : from;
    for (let i = 0; i < rows.length; i += 1) {
      const at = (start + i + rows.length) % rows.length;
      if (rows[at].startsWith(prefix)) return at;
    }
    return -1;
  };
}

// items: {label, icon, hint, sub, danger, disabled, tip, key (data-key), onSelect, radio | check (checked)} or "sep".
// `radio`/`check` rows are menuitemradio/menuitemcheckbox with a tick column. `at`: a pointer position.
export function openMenu(anchor, items, { at } = {}) {
  const again = menuOpen && menuOpen.anchor === anchor && !at;
  closeMenu(again);
  closePopover(false);
  if (again) return;
  const box = document.getElementById("menu");
  const sheet = inAppMode();
  const list = items.filter(Boolean);
  const ticks = list.some((item) => item !== "sep" && (item.radio || item.check));
  const entries = list.map((item) => {
    if (item === "sep") return h("div", { class: "menu-sep", role: "separator" });
    const role = item.radio ? "menuitemradio" : item.check ? "menuitemcheckbox" : "menuitem";
    const text = item.sub
      ? h("span", { class: "menu-main" }, h("span", { class: "menu-label" }, item.label), h("span", { class: "menu-sub" }, item.sub))
      : h("span", { class: "menu-label" }, item.label);
    return h("button", { type: "button", role, tabindex: "-1", class: item.danger ? "danger" : null,
      "aria-disabled": item.disabled ? "true" : null,
      "aria-checked": item.radio || item.check ? String(!!item.checked) : null,
      "data-tip": item.tip || null,
      "data-key": item.key || null,
      onpointermove: (e) => e.currentTarget.focus({ preventScroll: true }),
      onclick: () => {
        if (item.disabled) return;
        closeMenu(true);  // first: a dialog opened by the choice returns the focus to the anchor
        item.onSelect?.();
      } },
    ticks && h("span", { class: "menu-tick", "aria-hidden": "true" }, item.checked && icon("tick")),
    h("span", { class: "menu-icon", "aria-hidden": "true" }, item.icon && icon(item.icon)),
    text,
    item.hint && h("span", { class: "menu-hint" }, item.hint));
  });
  const buttons = entries.filter((e) => e.matches("button"));
  if (!buttons.length) return;

  box.replaceChildren(...entries);
  box.classList.toggle("sheet", sheet);
  box.classList.toggle("has-sub", list.some((item) => item !== "sep" && item.sub));
  box.setAttribute("aria-label", anchor.getAttribute?.("aria-label") || "메뉴");
  box.style.left = "";
  box.style.top = "";
  // Inside a modal dialog (the drawer) the menu must live in it to be above it and usable.
  (anchor.closest?.("dialog[open]") || document.body).append(box);
  box.hidden = false;
  if (!sheet) place(box, anchor, at);

  const off = new AbortController();
  const popup = anchor.hasAttribute?.("aria-haspopup");
  menuOpen = { anchor, key: anchor.getAttribute?.("data-key"), popup, off };
  if (!at) anchor.setAttribute?.("aria-expanded", "true");
  const options = { signal: off.signal, capture: true };
  const move = (index) => buttons[(index + buttons.length) % buttons.length].focus({ preventScroll: true });
  const find = typeahead(() => buttons.map((b) => b.querySelector(".menu-label").textContent));
  box.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    const index = buttons.indexOf(document.activeElement);
    const step = { ArrowDown: index + 1, ArrowUp: index < 0 ? -1 : index - 1, Home: 0, End: -1 }[e.key];
    if (step !== undefined) {
      e.preventDefault();
      move(step);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeMenu(true);
    } else if (e.key === "Tab") {
      closeMenu(true);
    } else if (e.key.length === 1 && e.key !== " " && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const found = find(e.key, index < 0 ? -1 : index);
      if (found >= 0) buttons[found].focus({ preventScroll: true });
    }
  }, { signal: off.signal });
  box.addEventListener("contextmenu", (e) => e.preventDefault(), { signal: off.signal });
  document.addEventListener("pointerdown", (e) => {
    if (box.contains(e.target) || (!at && anchor.contains(e.target))) return;
    closeMenu(false);
    // A tap on the scrim of a sheet only closes the sheet.
    if (sheet) swallowNextClick();
  }, options);
  addEventListener("resize", () => closeMenu(false), options);
  // Later, so that a scroll already on its way (focus moved a row into view) does not close it.
  setTimeout(() => {
    if (off.signal.aborted) return;
    document.addEventListener("scroll", (e) => { if (!box.contains(e.target)) closeMenu(false); }, options);
  }, 50);
  move(0);
}

function swallowNextClick() {
  const swallow = (click) => { click.preventDefault(); click.stopPropagation(); };
  document.addEventListener("click", swallow, { capture: true, once: true });
  setTimeout(() => document.removeEventListener("click", swallow, { capture: true }), 600);
}

function place(box, anchor, at) {
  box.style.left = "0px";
  box.style.top = "0px";
  const rect = anchor.getBoundingClientRect();
  const width = box.offsetWidth, height = box.offsetHeight;
  let x = at ? at.x : rect.left, y = at ? at.y : rect.bottom + 4;
  if (x + width > innerWidth - 8) x = (at ? at.x : rect.right) - width;
  if (y + height > innerHeight - 8) y = (at ? at.y : rect.top - 4) - height;
  box.style.left = `${Math.max(8, Math.min(x, innerWidth - width - 8))}px`;
  box.style.top = `${Math.max(8, Math.min(y, innerHeight - height - 8))}px`;
}

// --- popover / listbox --------------------------------------------------------------------------
//
// openPopover(anchor, options) -> { el, input, close(), update(patch) } (null when it was open: a second
// call from the same anchor closes it).
//   items     [{ value, label, sub, chips: [{label, kind}], aside, disabled, tip }, { group: "연결: …" }, …]
//   selected  the `value` of the current choice (ticked; the list opens on it)
//   onSelect  (item) => void, called after the popover closed and the focus went back to the anchor
//   title     head line (13/700); also the accessible name of the list
//   search    true | { label, placeholder }: a search field above the list (role=combobox); items are
//             filtered by label and sub; the focus stays in the field, arrows move the active option
//   status    { kind: "loading" | "error", text, action: { label, onclick } } replaces the list
//   empty     text when a search matches nothing
//   foot      node or text (12, --ink3); placement "auto" | "top" | "bottom"; onClose()
// ARIA: the anchor gets aria-haspopup=listbox, aria-expanded and aria-controls; the list is role=listbox with
// aria-activedescendant (on the field when there is one); options are role=option with aria-selected.
// Keys: Down/Up (Home/End without a field), typeahead, Enter selects, Esc closes without change, Tab closes.
// In app mode the popover is a bottom sheet. Classes: .pop .pop-head .pop-search .pop-list .pop-group
// .pop-opt(.active) .pop-tick .pop-main .pop-line .pop-label .pop-sub .pop-aside .pop-status .pop-foot.
let popOpen = null;  // { anchor, key, box, off, onClose }
let popSeq = 0;
const popBound = new WeakSet();

export const closePopover = (refocus = true) => {
  const state = popOpen;
  if (!state) return;
  popOpen = null;
  state.off.abort();
  state.box.remove();
  state.anchor.setAttribute?.("aria-expanded", "false");
  state.anchor.removeAttribute?.("aria-controls");
  state.onClose?.();
  if (!refocus) return;
  const back = state.anchor.isConnected ? state.anchor : state.key && byKey(document, state.key);
  back?.focus({ preventScroll: true });
};

export function openPopover(anchor, config = {}) {
  const again = popOpen && popOpen.anchor === anchor;
  closePopover(!!again);
  closeMenu(false);
  if (again) return null;
  let { items = [], status = null, selected } = config;
  const { title, search = false, onSelect, foot, placement = "auto", empty = "결과가 없습니다", onClose } = config;
  const searchOptions = search && typeof search === "object" ? search : {};
  const sheet = inAppMode();
  const id = `pop${++popSeq}`;
  let query = "", active = -1, options = [];  // options: [{ item, el }] of the shown, selectable rows

  // The anchor opens with Down as well (once per anchor).
  if (!popBound.has(anchor)) {
    popBound.add(anchor);
    anchor.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" && !popOpen && anchor.getAttribute("aria-disabled") !== "true") { e.preventDefault(); anchor.click(); }
    });
  }

  const list = h("div", { class: "pop-list", role: "listbox", id: `${id}-list`, tabindex: search ? "-1" : "0",
    "aria-label": title || anchor.getAttribute("aria-label") || "목록" });
  const note = h("div", { class: "pop-status", role: "status" });
  const field = search ? searchBox({ label: searchOptions.label || "검색", placeholder: searchOptions.placeholder || "검색",
    escape: false, oninput: (value) => { query = value; paint(); },
    attrs: { role: "combobox", "aria-expanded": "true", "aria-controls": `${id}-list`, "aria-autocomplete": "list" } }) : null;
  const holder = field && h("div", { class: "pop-search" }, field);
  const footer = h("div", { class: "pop-foot" }, foot);
  const box = h("div", { class: sheet ? "pop sheet" : "pop", id, tabindex: "-1" },
    title && h("div", { class: "pop-head" }, title), holder, note, list, footer);
  const focusTarget = field ? field.input : list;

  const setActive = (n, scroll = true) => {
    active = options.length ? Math.max(0, Math.min(n, options.length - 1)) : -1;
    options.forEach((o, i) => o.el.classList.toggle("active", i === active));
    if (active >= 0) {
      focusTarget.setAttribute("aria-activedescendant", options[active].el.id);
      if (scroll) options[active].el.scrollIntoView({ block: "nearest" });
    } else {
      focusTarget.removeAttribute("aria-activedescendant");
    }
  };
  const next = (from, step) => {  // the next enabled row, or -1
    for (let i = from; i >= 0 && i < options.length; i += step) if (!options[i].item.disabled) return i;
    return -1;
  };
  const choose = (n) => {
    const item = options[n]?.item;
    if (!item || item.disabled) return;
    closePopover(true);  // first: a dialog opened by the choice returns the focus to the anchor
    onSelect?.(item);
  };

  function paint() {
    const q = query.trim().toLocaleLowerCase();
    const shown = [];
    let group = null, seq = 0;
    options = [];
    const loading = status?.kind === "loading";
    note.replaceChildren();
    note.classList.toggle("error", status?.kind === "error");
    if (status) {
      note.append(loading
        ? h("div", { class: "pop-skel", "aria-busy": "true" }, h("span", { class: "sr" }, status.text || "불러오는 중"),
          h("div", { class: "skel w80" }), h("div", { class: "skel w60" }), h("div", { class: "skel w80" }))
        : h("p", null, status.text),
      status.action && h("div", { class: "row" }, btn(status.action.label, status.action.onclick, { kind: "small" })));
    }
    if (!status || status.kind === "error") {
      for (const item of items) {
        if (item.group) { group = item.group; continue; }
        if (q && !`${item.label} ${item.sub || ""}`.toLocaleLowerCase().includes(q)) continue;
        if (group) { shown.push(h("div", { class: "pop-group", role: "presentation" }, group)); group = null; }
        const on = selected !== undefined && item.value === selected;
        const el = h("div", { role: "option", id: `${id}-o${seq += 1}`, class: "pop-opt", "aria-selected": String(on),
          "aria-disabled": item.disabled ? "true" : null, "data-tip": item.tip || null,
          onpointermove: () => { const n = options.findIndex((o) => o.el === el); if (n !== active && !item.disabled) setActive(n, false); },
          onclick: () => choose(options.findIndex((o) => o.el === el)) },
        h("span", { class: "pop-tick", "aria-hidden": "true" }, on && icon("tick")),
        h("span", { class: "pop-main" },
          h("span", { class: "pop-line" }, h("span", { class: "pop-label" }, item.label),
            (item.chips || []).map((c) => h("span", { class: `chip ${c.kind || ""}`.trim() }, c.label))),
          item.sub && h("span", { class: "pop-sub" }, item.sub)),
        item.aside && h("span", { class: "pop-aside" }, item.aside));
        options.push({ item, el });
        shown.push(el);
      }
      if (!shown.length && !status) shown.push(h("div", { class: "pop-status", role: "presentation" }, empty));
    }
    list.replaceChildren(...shown);
    const current = options.findIndex((o) => selected !== undefined && o.item.value === selected && !o.item.disabled);
    setActive(q ? next(0, 1) : current >= 0 ? current : next(0, 1));
  }

  closeMenu(false);
  (anchor.closest?.("dialog[open]") || document.body).append(box);
  anchor.setAttribute("aria-haspopup", "listbox");
  anchor.setAttribute("aria-expanded", "true");
  anchor.setAttribute("aria-controls", `${id}-list`);
  const off = new AbortController();
  popOpen = { anchor, key: anchor.getAttribute("data-key"), box, off, onClose };
  paint();
  if (!sheet) placePop(box, anchor, placement);
  focusTarget.focus({ preventScroll: true });

  const find = typeahead(() => options.map((o) => o.item.label));
  box.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const keyed = { ArrowDown: () => next(active + 1, 1), ArrowUp: () => next(active - 1, -1) };
    if (!field) { keyed.Home = () => next(0, 1); keyed.End = () => next(options.length - 1, -1); }
    if (keyed[e.key]) {
      e.preventDefault();
      const n = keyed[e.key]();
      if (n >= 0) setActive(n);
    } else if (e.key === "Enter" || (e.key === " " && !field)) {
      e.preventDefault();
      choose(active);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closePopover(true);
    } else if (e.key === "Tab") {
      closePopover(true);
    } else if (!field && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const n = find(e.key, active);
      if (n >= 0 && !options[n].item.disabled) setActive(n);
    }
  }, { signal: off.signal });
  box.addEventListener("pointerdown", (e) => {
    if (!e.target.closest("input,button")) { e.preventDefault(); focusTarget.focus({ preventScroll: true }); }
  }, { signal: off.signal });
  const outside = { signal: off.signal, capture: true };
  document.addEventListener("pointerdown", (e) => {
    if (box.contains(e.target) || anchor.contains(e.target)) return;
    closePopover(false);
    if (sheet) swallowNextClick();
  }, outside);
  addEventListener("resize", () => closePopover(false), outside);
  setTimeout(() => {
    if (off.signal.aborted) return;
    document.addEventListener("scroll", (e) => { if (!box.contains(e.target)) closePopover(false); }, outside);
  }, 50);

  return {
    el: box, input: field?.input ?? null, close: () => closePopover(true),
    // New items, status or selection (a catalog that arrived): repainted, the typed filter kept.
    update(patch = {}) {
      if ("items" in patch) items = patch.items || [];
      if ("status" in patch) status = patch.status;
      if ("selected" in patch) selected = patch.selected;
      if (popOpen?.box !== box) return;
      paint();
      if (!sheet) placePop(box, anchor, placement);
    },
  };
}

// Above or below the anchor, left edges aligned; a "top" popover grows upwards from the anchor.
function placePop(box, anchor, placement) {
  const rect = anchor.getBoundingClientRect();
  const width = box.offsetWidth, height = box.offsetHeight;
  const below = innerHeight - rect.bottom - 14, above = rect.top - 14;
  const top = placement === "top" ? (above >= Math.min(height, 160) || above >= below)
    : placement === "bottom" ? !(below >= Math.min(height, 160) || below >= above)
      : below < height && above > below;
  let x = rect.left;
  if (x + width > innerWidth - 8) x = rect.right - width;
  box.style.left = `${Math.max(8, Math.min(x, innerWidth - width - 8))}px`;
  box.style.maxHeight = `${Math.max(160, Math.min(440, (top ? above : below)))}px`;
  if (top) {
    box.style.top = "auto";
    box.style.bottom = `${Math.max(8, innerHeight - rect.top + 6)}px`;
  } else {
    box.style.bottom = "auto";
    box.style.top = `${Math.max(8, rect.bottom + 6)}px`;
  }
}

// `data-tip` text in #tip: after half a second of hover, or at once on keyboard focus.
function tooltips() {
  let timer = null, target = null;
  const hide = () => {
    clearTimeout(timer);
    if (!target) return;
    target = null;
    const tip = document.getElementById("tip");
    tip.style.display = "none";
    document.body.append(tip);
  };
  const show = () => {
    // The tab bar writes its names under the icons.
    if (!target?.isConnected || menuOpen?.anchor === target || popOpen?.anchor === target || (inAppMode() && target.closest("#tabs"))) return;
    const tip = document.getElementById("tip");
    (target.closest("#drawer") || document.body).append(tip);
    tip.textContent = target.getAttribute("data-tip");
    tip.style.left = "0px";
    tip.style.top = "0px";
    tip.style.display = "block";
    const rect = target.getBoundingClientRect();
    const width = tip.offsetWidth, height = tip.offsetHeight;
    let x = rect.left + (rect.width - width) / 2, y = rect.bottom + 6;
    if (target.closest("#rail, #statusbar")) {
      x = rect.right + 8;
      y = rect.top + (rect.height - height) / 2;
    } else if (y + height > innerHeight - 4) {
      y = rect.top - height - 6;
    }
    tip.style.left = `${Math.max(4, Math.min(x, innerWidth - width - 4))}px`;
    tip.style.top = `${Math.max(4, y)}px`;
  };
  document.addEventListener("pointerover", (e) => {
    if (e.pointerType === "touch") return;
    const found = e.target.closest?.("[data-tip]") || null;
    if (found === target) return;
    hide();
    if (!found) return;
    target = found;
    timer = setTimeout(show, 500);
  });
  document.addEventListener("focusin", (e) => {
    hide();
    const found = e.target.closest?.("[data-tip]");
    if (!found || !e.target.matches(":focus-visible")) return;
    target = found;
    show();
  });
  document.addEventListener("focusout", hide);
  document.addEventListener("pointerdown", hide, true);
  document.addEventListener("scroll", hide, true);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); }, true);
}

// The panel's edge: drag, arrows, Home/End, double-click for the default. Writes --panel-w.
export function splitter(element, { min = 220, max = 480, reset = () => 280, read, commit }) {
  const set = (value) => {
    const width = Math.round(Math.min(max, Math.max(min, value)));
    root().style.setProperty("--panel-w", `${width}px`);
    element.setAttribute("aria-valuenow", String(width));
    return width;
  };
  element.setAttribute("aria-valuemin", String(min));
  element.setAttribute("aria-valuemax", String(max));
  element.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const start = e.clientX, from = read();
    let width = null;
    const off = new AbortController();
    element.setPointerCapture(e.pointerId);
    root().setAttribute("data-resizing", "");
    element.addEventListener("pointermove", (move) => { width = set(from + move.clientX - start); }, { signal: off.signal });
    const end = () => {
      off.abort();
      root().removeAttribute("data-resizing");
      if (width !== null) commit(width);
    };
    element.addEventListener("pointerup", end, { signal: off.signal });
    element.addEventListener("pointercancel", end, { signal: off.signal });
    element.addEventListener("lostpointercapture", end, { signal: off.signal });
  });
  element.addEventListener("keydown", (e) => {
    const width = { ArrowLeft: () => read() - 16, ArrowRight: () => read() + 16, Home: () => min, End: () => max }[e.key];
    if (!width) return;
    e.preventDefault();
    commit(set(width()));
  });
  element.addEventListener("dblclick", () => commit(set(reset())));
}

// --- a scope: categories and sources to narrow to (the chat's 질문 범위, the wiki's 자료 범위) --------------------

// A choice is a category id ("k…") or "s:" and the name of a source.
export function scopeList(categories, sourceNames, scope, { onchange } = {}) {
  const chosen = new Set(scope);
  const boxes = [];
  const row = (value, name, depth = 0) => {
    const box = h("input", { type: "checkbox", value, checked: chosen.has(value) });
    boxes.push(box);
    return h("label", { class: `check scope-d${Math.min(depth, 2)}`, title: name }, box, h("span", null, name));
  };
  const rows = (parent, depth) => categories.filter((c) => (c.parent ?? null) === parent)
    .flatMap((c) => [row(c.id, c.name, depth), ...rows(c.id, depth + 1)]);
  const group = (title, items) => items.length ? [h("div", { class: "scope-head" }, title), ...items] : [];
  const listed = [...group("자료", sourceNames.map((name) => row(`s:${name}`, name === "wiki" ? "위키" : name))),
    ...group("분류", rows(null, 0))];
  const ids = () => boxes.filter((box) => box.checked).map((box) => box.value);
  const all = h("input", { type: "checkbox", checked: !boxes.some((box) => box.checked) });
  const changed = () => onchange?.(ids());
  all.addEventListener("change", () => {
    for (const box of boxes) box.checked = false;
    all.checked = true;
    changed();
  });
  for (const box of boxes) {
    box.addEventListener("change", () => { all.checked = !boxes.some((b) => b.checked); changed(); });
  }
  const search = boxes.length > 8 && h("input", { type: "search", class: "input", placeholder: "이름으로 찾기",
    "aria-label": "범위 이름으로 찾기", autocomplete: "off" });
  if (search) {
    search.addEventListener("input", () => {
      const wanted = search.value.trim().toLowerCase();
      for (const box of boxes) box.parentElement.hidden = !box.parentElement.textContent.toLowerCase().includes(wanted);
    });
    search.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });
  }
  return { nodes: [search, h("div", { class: "scope-list", role: "group", "aria-label": "범위" },
    h("label", { class: "check" }, all, h("span", null, "전체")), listed)], ids };
}

// The data conversation has persistent scope, unlike the wiki picker or one-message attachments.
// Keep a single set of checkboxes across filters so that hidden selections are never lost.
export function questionScopeList(groups, scope, onchange) {
  const selected = new Set(scope);
  const search = h("input", { type: "search", class: "input", placeholder: "이름, 분류 경로, 자료 종류 검색",
    "aria-label": "질문 범위 검색", autocomplete: "off" });
  const list = h("div", { class: "scope-list", role: "group", "aria-label": "질문 범위 목록" });
  const empty = h("p", { class: "qs-empty", role: "status" });
  const preview = h("div", { class: "qs-preview" });
  const normalize = (text) => text.normalize("NFC").toLocaleLowerCase();
  const rows = [];
  const sections = groups.filter((group) => group.items.length).map(({ title, glyph, items, category }) => {
    const count = h("span");
    const entries = items.map(({ id, name, detail, terms }) => {
      const box = h("input", { type: "checkbox", value: id, checked: selected.has(id),
        "aria-label": [title, name, detail].filter(Boolean).join(" · ") });
      const label = h("label", { class: "check", title: [name, detail].filter(Boolean).join(" · ") },
        box, h("span", null, name), detail && h("small", null, detail));
      const row = { id, name, box, label, glyph, match: normalize([title, name, detail, terms].join(" ")) };
      rows.push(row);
      box.addEventListener("change", () => {
        update();
        if (label.hidden) focusFirst();
      });
      return row;
    });
    const node = h("section", { class: "qs-section", "aria-label": title },
      h("h3", { class: "scope-head" }, icon(glyph, "s14"), title, count), entries.map((row) => row.label));
    return { category, entries, count, node };
  });
  fill(list, sections.map(({ node }) => node), empty);
  const ids = () => rows.filter(({ box }) => box.checked).map(({ id }) => id);
  const focusFirst = () => (rows.find(({ label }) => !label.hidden)?.box || search).focus();
  let view = "all";
  const filters = h("div", { class: "qs-filters", role: "group", "aria-label": "표시할 항목" });
  const controls = [["all", "모두"], ["categories", "분류"], ["sources", "개별 자료"], ["picked", "선택"]]
    .map(([key, label]) => h("button", { type: "button", "data-key": `scope-${key}`,
      onclick: () => {
        view = key;
        if (key === "picked") search.value = "";
        filter(true);
      } }, label));
  fill(filters, controls);
  function filter(rewind) {
    const words = normalize(search.value.trim()).split(/\s+/);
    let visible = 0;
    for (const { node, category, entries, count } of sections) {
      const included = view === "all" || view === "picked" || (view === "categories") === !!category;
      let n = 0;
      for (const { label, box, match } of entries) {
        label.hidden = !included || (view === "picked" && !box.checked) || !words.every((word) => match.includes(word));
        if (!label.hidden) n++;
      }
      node.hidden = !n;
      count.textContent = num(n);
      visible += n;
    }
    for (const control of controls) control.setAttribute("aria-pressed", String(control.dataset.key === `scope-${view}`));
    empty.hidden = !!visible;
    if (!visible) empty.textContent = view === "picked" && !search.value ? "선택한 항목이 없습니다." : "검색 결과가 없습니다.";
    if (rewind) list.scrollTop = 0;
  }
  function reset() {
    for (const { box } of rows) box.checked = false;
    view = "all";
    search.value = "";
    update();
    list.scrollTop = 0;
    controls[0].focus();
  }
  function update() {
    const picked = rows.filter(({ box }) => box.checked);
    controls[3].textContent = `선택 ${num(picked.length)}`;
    const chips = picked.slice(0, 2).map(({ name, glyph, box }, index) => h("button", {
      type: "button", class: "qs-chip", title: name, "aria-label": `${name} 해제`,
      onclick: () => {
        box.checked = false;
        update();
        (preview.querySelectorAll(".qs-chip")[index] || controls[3]).focus();
      },
    }, icon(glyph, "s14"), h("span", null, name), icon("x", "s14")));
    fill(preview, picked.length ? [
      chips, picked.length > 2 && h("button", { type: "button", class: "qs-extra", "aria-label": "선택한 항목 모두 보기",
        onclick: () => { controls[3].click(); controls[3].focus(); } }, `+${num(picked.length - 2)}`),
      h("button", { type: "button", "data-key": "scope-reset", onclick: reset }, "전체로 초기화"),
    ] : [icon("check", "s14"), "전체 자료에서 검색합니다."]);
    filter(false);
    onchange(ids());
  }
  search.addEventListener("input", () => filter(true));
  search.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    if (e.key === "Enter") e.preventDefault();
    if (e.key === "ArrowDown") { e.preventDefault(); focusFirst(); }
  });
  update();
  return { nodes: [h("div", { class: "qs-tools" }, search, filters), preview, list], ids };
}
