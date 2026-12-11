// Shared building blocks. Everything from the server reaches the page as text nodes or
// attributes, never as markup.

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

export function btn(label, onclick, options = {}) {
  const { kind = "", glyph, attrs = {} } = options;
  return h("button", { type: "button", class: `btn ${kind}`.trim(), onclick, ...attrs },
    glyph && icon(glyph), label);
}

// --- messages -----------------------------------------------------------------------------------

const GLYPH = { info: null, warn: "warn", crit: "warn", good: "tick" };

export function callout(kind, content, options = {}) {
  const { head, action, glyph = GLYPH[kind] } = options;
  return h("div", { class: `callout ${kind}`, role: kind === "crit" ? "alert" : null },
    glyph && icon(glyph),
    h("div", { class: "body" }, head && h("p", { class: "head" }, head), content),
    action);
}

export const errorCallout = (error, head) => callout("crit", [
  h("p", { class: "message" }, error.message || String(error)),
  error.snippet && codeBlock(error.snippet),
], { head });

export function toast(message) {
  const box = document.getElementById("toasts");
  const item = h("div", { class: "toast" }, message);
  box.append(item);
  while (box.children.length > 2) box.firstChild.remove();
  setTimeout(() => item.remove(), 3000);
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

export const copyButton = (text, source, key, label = "복사") =>
  btn(label, (e) => copyText(text, source || e.currentTarget.previousElementSibling), {
    kind: "small", glyph: "copy", attrs: { "data-key": key },
  });

export function codeBlock(text, options = {}) {
  const { key, cls = "" } = options;
  const pre = h("pre", { class: `code ${cls}`.trim(), lang: "en", translate: "no", tabindex: "0" }, text);
  return h("div", { class: "codebox" }, pre, copyButton(text, pre, key));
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
export function openDialog({ title, body, footer, onSubmit, onClose }) {
  const dialog = document.getElementById("dlg");
  if (dialog.open) dialog.close();
  const turn = ++opened;
  const opener = document.activeElement;
  const openerKey = opener?.getAttribute?.("data-key");
  const problem = h("div", { class: "dlg-error" });
  const content = h("div", { class: "dlg-body" }, body);
  const form = h("form", { novalidate: true },
    h("header", null, h("h2", { id: "dlg-title" }, title),
      btn(null, () => dialog.close(), { kind: "quiet iconbtn", glyph: "x", attrs: { "aria-label": "닫기" } })),
    content,
    problem,  // outside the scrolling part: a refusal is never out of sight
    footer && h("footer", null, footer));
  form.addEventListener("submit", (e) => { e.preventDefault(); onSubmit?.(e); });
  fill(dialog, form);
  dialog.addEventListener("close", () => {
    onClose?.();
    if (turn !== opened) return;  // another dialog took over: it keeps the focus
    const back = opener?.isConnected && opener !== document.body ? opener : openerKey && byKey(document, openerKey);
    back?.focus({ preventScroll: true });
  }, { once: true });
  dialog.showModal();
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

export const num = (value) => value.toLocaleString("ko-KR", { maximumFractionDigits: 10 });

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

export const tableButtons = (result, name, key) => [
  btn("표 복사", () => copyTable(result), { kind: "quiet small", glyph: "copy", attrs: { "data-key": `${key}-copy` } }),
  btn("CSV", () => downloadCsv(result, name), { kind: "quiet small", glyph: "down", attrs: { "data-key": `${key}-csv` } }),
];

function tableOf(result, rows) {
  const numeric = result.columns.map((_, i) => result.rows.some((row) => typeof row[i] === "number")
    && result.rows.every((row) => row[i] === null || typeof row[i] === "number"));
  return h("table", null,
    h("thead", null, h("tr", null, result.columns.map((c, i) => h("th", { class: numeric[i] ? "n" : null, scope: "col" }, c)))),
    h("tbody", null, rows.map((row) => h("tr", null, row.map((v, i) =>
      h("td", { class: numeric[i] ? "n" : typeof v === "string" && v.length > 32 ? "wrap" : null },
        v === null || v === undefined ? h("span", { class: "null" }, "–") : cellText(v)))))));
}

// `first`: show that many rows, with a button for the rest.
export function dataTable(result, { label, first, key, footer = true } = {}) {
  const box = h("div", { class: "card tablecard" });
  let all = false;
  const paint = () => {
    const short = first && !all && result.rows.length > first;
    const count = result.truncated ? `${num(result.rows.length)}행까지만 표시합니다` : `${num(result.rows.length)}행`;
    fill(box,
      h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": label || "결과 표", "data-scroll": key },
        tableOf(result, short ? result.rows.slice(0, first) : result.rows)),
      (footer || (first && result.rows.length > first)) && h("div", { class: "tablefoot" }, h("span", null, count),
        first && result.rows.length > first && btn(short ? `전체 ${num(result.rows.length)}행 보기` : "접기",
          () => { all = !all; paint(); }, { kind: "quiet small", attrs: { "data-key": `${key}-all` } })));
  };
  paint();
  return box;
}
