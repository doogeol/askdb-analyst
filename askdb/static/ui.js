// Shared building blocks. Everything from the server reaches the page as text nodes or
// attributes, never as markup.
import { tokens } from "./code.js";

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
    kind: "quiet small", glyph: "copy", attrs: { "data-key": key },
  });

const unfolded = new Set();  // keys of long code blocks the reader has opened
const FOLD = 24;

// Highlighted with code.js when `lang` is given. `cls: "pre"` keeps long lines unwrapped.
export function codeBlock(text, options = {}) {
  const { key, lang = "", cls = "" } = options;
  const source = String(text ?? "");
  const pre = h("pre", { class: `code ${lang ? "" : "wrap"} ${cls}`.replace(/\s+/g, " ").trim(),
    lang: "en", translate: "no", tabindex: "0" },
  lang ? tokens(lang, source).map(([name, part]) => (name ? h("span", { class: name }, part) : part)) : source);
  const box = h("div", { class: "codebox" });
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
  box.append(h("div", { class: "codehead" }, h("span", { class: "codelang" }, lang), more, copyButton(source, pre, key)), pre);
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
export function openDialog({ title, body, footer, onSubmit, onClose }) {
  closeMenu(false);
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

// --- the shell: view heading, menu, tooltip, splitter -------------------------------------------

const root = () => document.documentElement;
const inAppMode = () => root().getAttribute("data-mode") === "app";

export function setApp(given) {
  app = given;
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
    keyed(iconButton("panel", "대화 목록 열기", () => app.togglePanel(), { cls: "vh-panel" }), "vh-panel"),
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

// items: {label, icon, hint, danger, disabled, onSelect} or "sep". `at`: a pointer position.
export function openMenu(anchor, items, { at } = {}) {
  const again = menuOpen && menuOpen.anchor === anchor && !at;
  closeMenu(again);
  if (again) return;
  const box = document.getElementById("menu");
  const sheet = inAppMode();
  const entries = items.filter(Boolean).map((item) => (item === "sep"
    ? h("div", { class: "menu-sep", role: "separator" })
    : h("button", { type: "button", role: "menuitem", tabindex: "-1", class: item.danger ? "danger" : null,
      "aria-disabled": item.disabled ? "true" : null,
      onpointermove: (e) => e.currentTarget.focus({ preventScroll: true }),
      onclick: () => {
        if (item.disabled) return;
        closeMenu(true);  // first: a dialog opened by the choice returns the focus to the anchor
        item.onSelect?.();
      } },
    h("span", { class: "menu-icon", "aria-hidden": "true" }, item.icon && icon(item.icon)),
    h("span", { class: "menu-label" }, item.label),
    item.hint && h("span", { class: "menu-hint" }, item.hint))));
  const buttons = entries.filter((e) => e.matches("button"));
  if (!buttons.length) return;

  box.replaceChildren(...entries);
  box.classList.toggle("sheet", sheet);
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
  box.addEventListener("keydown", (e) => {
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
      const letter = e.key.toLocaleLowerCase();
      const order = buttons.map((_, i) => buttons[(index + 1 + i) % buttons.length]);
      order.find((b) => b.querySelector(".menu-label").textContent.toLocaleLowerCase().startsWith(letter))?.focus();
    }
  }, { signal: off.signal });
  box.addEventListener("contextmenu", (e) => e.preventDefault(), { signal: off.signal });
  document.addEventListener("pointerdown", (e) => {
    if (box.contains(e.target) || (!at && anchor.contains(e.target))) return;
    closeMenu(false);
    // A tap on the scrim of a sheet only closes the sheet.
    if (sheet) {
      const swallow = (click) => { click.preventDefault(); click.stopPropagation(); };
      document.addEventListener("click", swallow, { capture: true, once: true });
      setTimeout(() => document.removeEventListener("click", swallow, { capture: true }), 600);
    }
  }, options);
  addEventListener("resize", () => closeMenu(false), options);
  // Later, so that a scroll already on its way (focus moved a row into view) does not close it.
  setTimeout(() => {
    if (off.signal.aborted) return;
    document.addEventListener("scroll", (e) => { if (!box.contains(e.target)) closeMenu(false); }, options);
  }, 50);
  move(0);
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
    if (!target?.isConnected || menuOpen?.anchor === target || (inAppMode() && target.closest("#tabs"))) return;
    const tip = document.getElementById("tip");
    (target.closest("#drawer") || document.body).append(tip);
    tip.textContent = target.getAttribute("data-tip");
    tip.style.left = "0px";
    tip.style.top = "0px";
    tip.style.display = "block";
    const rect = target.getBoundingClientRect();
    const width = tip.offsetWidth, height = tip.offsetHeight;
    let x = rect.left + (rect.width - width) / 2, y = rect.bottom + 6;
    if (target.closest("#rail")) {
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
