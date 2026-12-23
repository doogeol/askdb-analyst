// Layout quality gate, tables and text (docs/design-layout-qa.md §5, §6). One line adopts it anywhere a table or a
// paragraph of arrows is put in the page:
//
//     import { checkIn } from "./tableqa.js";
//     checkIn(root);        // after the nodes are in the document; returns at once
//
// The check runs when the browser is idle, in slices of a few ms: it reads what the tables look like (visible rows,
// the first 30 and a sample of the rest, never every row of a 1,000-row table), repairs by class in a fixed order, reads
// again, and says what it did in one quiet line (qaNote). Nothing here is created at import: the module loads in a
// bare JavaScript engine for the tests.
import { TABLE_RULES, TABLE_HARD, TABLE_WEIGHTS, summarize, say } from "./layoutqa.js";

const ARROWS = "→⇒↔←▶▷➜➔⟶";
const ARROW = new RegExp(`[${ARROWS}]`);
const ARROW_BOUND = new RegExp(`(\\S{0,6}\\s*[${ARROWS}])`, "g");
const NUMBER = /^[-+]?[\d,.]*\d[\d,.]*%?$/;
const SLICE_MS = 8;
const SAMPLE = 90;

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false && k !== ""));
  return node;
}

// --- the quiet state (§6) ---------------------------------------------------------------------------------------

const notes = new WeakMap();   // host -> [note, list]
let listSeq = 0;

export function wordOf(record) {
  const what = record.what === "table" ? "표 검수 통과" : "레이아웃 검사 통과";
  if (record.state === "fixed") return `자동으로 고친 항목 ${record.fixed.length}개`;
  if (record.state === "fallback") return "자동 배치로 다시 그렸습니다";
  if (record.state === "unfixed") return `고치지 못한 항목 ${Math.max(1, record.left.length)}개`;
  return what;
}

// `host`: the card or figure; `opts.after`: the child of host the note goes after (default: the end);
// `opts.extra`: nodes put beside 자세히 (the table's 카드로 보기). Calling again replaces the earlier note.
export function qaNote(host, record, opts = {}) {
  if (!host || !record) return null;
  for (const old of notes.get(host) || []) old.remove();
  const word = wordOf(record);
  const quiet = record.state === "pass";
  const compact = !!host.closest?.(".dc-diagram");
  const has = record.fixed.length || record.left.length;
  const glyph = quiet || record.state === "fixed" ? "✓" : "△";
  const id = `lql${++listSeq}`;
  const list = el("ul", { class: "lq-list", id, hidden: true },
    record.fixed.map((f) => el("li", { class: "lq-item" }, f.text)),
    record.left.map((f) => el("li", { class: "lq-item lq-left" }, el("span", { class: "lq-tag" }, "남음 "), f.text)));
  const button = !quiet && has ? el("button", { type: "button", class: "btn quiet small", "aria-expanded": "false", "aria-controls": id,
    onclick: () => {
      list.hidden = !list.hidden;
      button.setAttribute("aria-expanded", String(!list.hidden));
    } }, "자세히") : null;
  const note = el("p", { class: `lq-note lq-${record.state}${compact ? " lq-compact" : ""}`, role: "status",
    title: compact ? word : null },
  el("span", { class: "lq-glyph", "aria-hidden": "true" }, glyph),
  el("span", { class: "lq-word" }, word), button, ...(opts.extra || []));
  const nodes = [note, list];
  if (opts.after && opts.after.parentNode === host) opts.after.after(...nodes); else host.append(...nodes);
  notes.set(host, nodes);
  note.record = record;
  return note;
}

// --- reading a table (§5.2) -------------------------------------------------------------------------------------

const rowsOf = (table) => [...table.tBodies].flatMap((body) => [...body.rows]);

// The rows read: the visible ones, the first 30 and every k-th: at most about SAMPLE however long the table is.
export function sampleRows(rows, wrap, tableHeight = 0) {
  const n = rows.length;
  if (n <= SAMPLE) return rows;
  const pick = new Set();
  for (let i = 0; i < 30; i += 1) pick.add(i);
  const step = Math.ceil(n / 30);
  for (let i = 0; i < n; i += step) pick.add(i);
  const each = (tableHeight || wrap.scrollHeight || n * 30) / n || 30;
  const from = Math.max(0, Math.floor((wrap.scrollTop || 0) / each) - 1);
  const to = Math.min(n, Math.ceil(((wrap.scrollTop || 0) + (wrap.clientHeight || 400)) / each) + 1);
  for (let i = from; i < Math.min(to, from + 30); i += 1) pick.add(i);
  return [...pick].sort((a, b) => a - b).map((i) => rows[i]);
}

// Arrow glyphs that are the first thing on a line of `node` (T5). Reads only.
export function arrowStarts(node) {
  let n = 0;
  const walker = document.createTreeWalker(node, 4);   // SHOW_TEXT
  const range = document.createRange();
  for (let text = walker.nextNode(); text; text = walker.nextNode()) {
    const s = text.textContent;
    if (!ARROW.test(s)) continue;
    for (let i = 1; i < s.length; i += 1) {
      if (!ARROW.test(s[i])) continue;
      range.setStart(text, i); range.setEnd(text, i + 1);
      const a = range.getClientRects()[0];
      range.setStart(text, i - 1); range.setEnd(text, i);
      const b = range.getClientRects()[0];
      if (a && b && a.top - b.top > 4) n += 1;
    }
  }
  return n;
}

// -> {items: [{rule, hard, n, where}], counts, hard, score, cols}. Reads only.
export function inspectTable(table, wrap) {
  const counts = {}, where = {};
  const add = (rule, at) => { counts[rule] = (counts[rule] || 0) + 1; (where[rule] = where[rule] || []).push(at); };
  const cards = !!table.closest(".tq-cards");   // each cell is a line "header: value" there
  const rows = rowsOf(table);
  const picked = sampleRows(rows, wrap, table.offsetHeight);
  const head = table.tHead && table.tHead.rows[0] ? [...table.tHead.rows[0].cells] : [];
  const width = wrap.clientWidth;
  if (wrap.scrollWidth > width + 1) add("t_hscroll", "table");
  const columns = [];   // per column: widest body cell, texts
  const body = [];
  for (const tr of picked) {
    [...tr.cells].forEach((cell, c) => {
      const info = columns[c] || (columns[c] = { widest: 0, texts: [], numeric: 0, filled: 0 });
      const text = cell.textContent.trim();
      body.push([cell, c, text]);
      info.widest = Math.max(info.widest, cell.scrollWidth);
      info.texts.push(text.length);
      if (text) { info.filled += 1; if (NUMBER.test(text)) info.numeric += 1; }
    });
  }
  const first = picked[0] ? [...picked[0].cells] : [];
  for (const [cell, c, text] of body) {
    if (cell.classList.contains("tq-clip")) continue;
    if (cell.scrollWidth > cell.clientWidth + 1) add("t_cell_overflow", [c, text.slice(0, 20)]);
    const r = cell.getBoundingClientRect();
    if (cell.firstElementChild) {
      for (const child of cell.querySelectorAll("*")) {
        const q = child.getBoundingClientRect();
        if (q.width && (q.right > r.right + 1 || q.left < r.left - 1)) { add("t_child_out", [c, text.slice(0, 20)]); break; }
      }
      for (const code of cell.querySelectorAll("code")) {
        const pieces = code.getClientRects().length, len = code.textContent.length;
        if (pieces > 1 && len / pieces < 12) { add("t_code_chopped", [c, code.textContent.slice(0, 20)]); break; }
      }
    }
    const style = getComputedStyle(cell);
    if (!cards && /\S{25,}/.test(text) && r.width > 0.45 * width && style.overflowWrap !== "anywhere") add("t_token_wide", [c, text.slice(0, 20)]);
    const col = columns[c];
    if (!cards && NUMBER.test(text) && col.numeric === col.filled && !/^(right|end)$/.test(style.textAlign)) add("t_num_align", [c, text]);
    if (ARROW.test(text) && arrowStarts(cell)) add("x_arrow_start", [c, text.slice(0, 20)]);
  }
  head.forEach((th, c) => {
    const col = columns[c];
    if (col && col.widest && th.scrollWidth > 1.6 * col.widest && wrap.scrollWidth > width + 1) add("t_head_forces", [c, th.textContent.slice(0, 20)]);
    if (first[c] && !cards) {
      const a = th.getBoundingClientRect(), b = first[c].getBoundingClientRect();
      if (Math.abs(a.left - b.left) > 1 || Math.abs(a.right - b.right) > 1) add("t_head_x", c);
    }
  });
  if (first[0] && parseFloat(getComputedStyle(first[0]).fontSize) < 11) add("t_small", "table");
  const items = TABLE_RULES.filter((rule) => counts[rule]).map((rule) => ({ rule, hard: TABLE_HARD.has(rule), n: counts[rule], where: where[rule].slice(0, 6) }));
  const hard = items.reduce((sum, i) => sum + (i.hard ? i.n : 0), 0);
  const score = 1000 * hard + items.reduce((sum, i) => sum + (i.hard ? 0 : (TABLE_WEIGHTS[i.rule] || 0) * i.n), 0);
  return { items, counts, hard, score, columns, rows: rows.length };
}

// --- repairs (§5.3): classes only, in a fixed order -------------------------------------------------------------

const LONG_CODE = 16;

// T2: break only at a delimiter with at least 12 characters on each side, including the final line.
export function softBreaks(code) {
  const text = code.textContent;
  if (text.length <= LONG_CODE || code.querySelector("wbr") || code.childElementCount) return false;
  const parts = [];
  let from = 0;
  for (let i = 0; i < text.length - 1; i += 1) {
    if ("_./-".includes(text[i]) && i + 1 - from >= 12 && text.length - (i + 1) >= 12) { parts.push(text.slice(from, i + 1)); from = i + 1; }
  }
  if (!parts.length) return false;
  parts.push(text.slice(from));
  code.replaceChildren(...parts.flatMap((p, k) => (k ? [document.createElement("wbr"), p] : [p])));
  return true;
}

// T5: the arrow and the end of the word before it are kept together; the characters are unchanged.
export function bindArrows(root) {
  let bound = 0;
  const walker = document.createTreeWalker(root, 4);
  const todo = [];
  for (let text = walker.nextNode(); text; text = walker.nextNode()) {
    if (!ARROW.test(text.textContent)) continue;
    if (text.parentElement && text.parentElement.closest("code,pre,.tq-nb,script,style,textarea")) continue;
    todo.push(text);
  }
  for (const text of todo) {
    const s = text.textContent;
    const parts = [];
    let last = 0;
    s.replace(ARROW_BOUND, (found, _g, at) => {
      if (at > last) parts.push(s.slice(last, at));
      parts.push(el("span", { class: "tq-nb" }, found));
      last = at + found.length;
      bound += 1;
      return found;
    });
    if (!parts.length) continue;
    if (last < s.length) parts.push(s.slice(last));
    text.replaceWith(...parts);
  }
  return bound;
}

const floorOf = (texts) => {
  const sorted = texts.filter((n) => n > 0).sort((a, b) => a - b);
  const median = sorted.length ? sorted[Math.floor(sorted.length / 2)] : 0;
  return median <= 6 ? "s" : median <= 14 ? "m" : "l";
};

// Round one: what the found rules call for, in the order of §5.3 1-5. -> changes [{rule, n}] that are not rules.
export function repairTable(table, wrap, found) {
  const c = found.counts;
  const changes = [];
  if (c.t_token_wide || c.t_cell_overflow || c.t_child_out) table.classList.add("tq-any");
  if (c.t_code_chopped || table.querySelector("td code")) {
    table.classList.add("tq-code");
    for (const code of table.querySelectorAll("td code")) softBreaks(code);
  }
  if (c.t_head_forces || (c.t_hscroll && found.columns.length > 1)) table.classList.add("tq-headwrap");
  if (table.classList.contains("tq-any") || table.classList.contains("tq-headwrap")) {
    const heads = table.tHead && table.tHead.rows[0] ? [...table.tHead.rows[0].cells] : [];
    heads.forEach((th, i) => {
      const col = found.columns[i];
      if (col && !th.classList.contains("n")) th.classList.add(`tq-min-${floorOf(col.texts)}`);
    });
  }
  if (c.t_num_align) {
    found.columns.forEach((col, i) => {
      if (col && col.filled && col.numeric === col.filled) for (const cell of table.querySelectorAll(`tr > :nth-child(${i + 1})`)) cell.classList.add("n");
    });
  }
  if (c.x_arrow_start || [...table.querySelectorAll("td,th")].slice(0, 600).some((cell) => ARROW.test(cell.textContent))) bindArrows(table);
  return changes;
}

let hintSeq = 0;
export function scrollOn(wrap) {
  wrap.classList.add("lq-scroll");
  const card = wrap.parentNode;
  let hint = card.querySelector(":scope > .lq-hint");
  if (!hint) {
    hint = el("p", { class: "lq-hint", id: `lqh${++hintSeq}` }, "옆으로 밀어 더 보기");
    wrap.after(hint);
  }
  wrap.setAttribute("aria-describedby", hint.id);
  const edge = () => wrap.classList.toggle("lq-end", wrap.scrollLeft + wrap.clientWidth >= wrap.scrollWidth - 1);
  if (!wrap.qaScroll) { wrap.qaScroll = true; wrap.addEventListener("scroll", edge, { passive: true }); }
  edge();
}
export function scrollOff(wrap) {
  wrap.classList.remove("lq-scroll", "lq-end");
  wrap.removeAttribute("aria-describedby");
  wrap.parentNode.querySelector(":scope > .lq-hint")?.remove();
}

function cardsOn(card, table) {
  const heads = table.tHead && table.tHead.rows[0] ? [...table.tHead.rows[0].cells].map((th) => th.textContent.trim()) : [];
  for (const tr of rowsOf(table)) [...tr.cells].forEach((td, i) => { if (!td.hasAttribute("data-th")) td.setAttribute("data-th", heads[i] || ""); });
  card.classList.add("tq-cards");
}

// Round two: what is still wrong after the classes: scroll hint, cards on a narrow screen, a clipped cell (§5.3 6-8).
export function repairMore(card, table, wrap, found) {
  const changes = [];
  const c = found.counts;
  if (c.t_hscroll) {
    scrollOn(wrap);
    const columns = found.columns.length;
    if (card.dataset.tqView !== "table" && wrap.clientWidth < 480 && (columns >= 5 || wrap.scrollWidth > 2 * wrap.clientWidth)) {
      scrollOff(wrap);
      cardsOn(card, table);
      changes.push({ rule: "cards", n: 1 });
    }
  }
  if (c.t_cell_overflow || c.t_child_out) {
    let n = 0;
    for (const tr of sampleRows(rowsOf(table), wrap, table.offsetHeight)) for (const td of tr.cells) {
      if (td.scrollWidth > td.clientWidth + 1 || td.classList.contains("tq-clip")) {
        td.classList.add("tq-clip");
        td.setAttribute("title", td.textContent.trim());
        td.setAttribute("tabindex", "0");
        n += 1;
      }
    }
    if (n) changes.push({ rule: "clip", n });
  }
  return changes;
}

function openClips(table) {
  if (table.qaClip) return;
  table.qaClip = true;
  const toggle = (event) => {
    const cell = event.target.closest && event.target.closest(".tq-clip");
    if (!cell || !table.contains(cell)) return;
    if (event.type === "keydown" && event.key !== "Enter") return;
    cell.classList.toggle("tq-open");
    cell.setAttribute("aria-expanded", String(cell.classList.contains("tq-open")));
  };
  table.addEventListener("click", toggle);
  table.addEventListener("keydown", toggle);
}

function reset(card, table, wrap) {
  table.classList.remove("tq-any", "tq-code", "tq-headwrap");
  for (const th of table.querySelectorAll("th[class*=tq-min-]")) th.classList.remove("tq-min-s", "tq-min-m", "tq-min-l");
  for (const cell of table.querySelectorAll(".tq-clip")) cell.classList.remove("tq-clip", "tq-open");
  scrollOff(wrap);
  if (card.dataset.tqView !== "cards") card.classList.remove("tq-cards");
}

// The whole check of one table card: inspect, repair, inspect, repair what is left, inspect, say. Several cards go
// through the same phase together so that the page is measured once per phase, not once per table.
function checkCards(cards, note = true) {
  const jobs = [];
  for (const card of cards) {
    const wrap = card.querySelector(":scope > .tablewrap, .tablewrap");
    const table = wrap && wrap.querySelector("table");
    if (!table || !wrap.clientWidth) continue;   // not shown now: the resize watch tries again when it is
    jobs.push({ card, wrap, table, changes: [] });
  }
  for (const j of jobs) reset(j.card, j.table, j.wrap);
  for (const j of jobs) j.before = inspectTable(j.table, j.wrap);
  for (const j of jobs) if (j.before.items.length || j.table.querySelector("td code")) j.changes.push(...repairTable(j.table, j.wrap, j.before));
  for (const j of jobs) j.mid = inspectTable(j.table, j.wrap);
  for (const j of jobs) if (j.mid.items.length) j.changes.push(...repairMore(j.card, j.table, j.wrap, j.mid));
  for (const j of jobs) j.after = inspectTable(j.table, j.wrap);
  for (const j of jobs) finish(j, note);
  return jobs.map((j) => j.record);
}

function finish(j, note) {
  const { card, wrap, table, before, after, changes } = j;
  const cards = changes.some((c) => c.rule === "cards");
  const scrolled = wrap.classList.contains("lq-scroll");
  const was = { ...before, counts: { ...before.counts }, items: before.items.slice() };
  const now = { ...after, counts: { ...after.counts }, items: after.items.slice() };
  const drop = (rule) => { delete was.counts[rule]; was.items = was.items.filter((i) => i.rule !== rule); };
  if (cards) drop("t_hscroll");
  if (scrolled) {   // a table that scrolls with a hint is the repair, not what is left
    now.items = now.items.filter((i) => i.rule !== "t_hscroll");
    delete now.counts.t_hscroll;
    now.score = now.items.reduce((sum, i) => sum + (i.hard ? 1000 : TABLE_WEIGHTS[i.rule] || 0) * i.n, 0);
    now.hard = now.items.reduce((sum, i) => sum + (i.hard ? i.n : 0), 0);
  }
  if (before.counts.t_hscroll && !cards) {
    changes.push({ rule: "t_hscroll", n: 1, text: scrolled ? say("scroll", 1, true) : "줄 바꿈으로 옆으로 밀지 않아도 보이게 했습니다" });
  }
  const record = summarize(was, now, changes, { what: "table" });
  if (record.state === "pass" && record.fixed.length) record.state = "fixed";
  if (record.state === "unfixed" && !now.hard && now.score <= 4 * 24 && record.left.length === 0) record.state = record.fixed.length ? "fixed" : "pass";
  if (j.table.querySelector(".tq-clip")) openClips(table);
  j.record = record;
  card.qa = record;
  wrap.dataset.qa = String(Math.round(wrap.clientWidth));
  watch(card, wrap);
  if (!note) return;
  const extra = [];
  if (card.classList.contains("tq-cards") || card.dataset.tqView) {
    const toggle = el("button", { type: "button", class: "btn quiet small", onclick: () => {
      const toCards = !card.classList.contains("tq-cards");
      card.classList.toggle("tq-cards", toCards);
      card.dataset.tqView = toCards ? "cards" : "table";
      if (toCards) { cardsOn(card, table); scrollOff(wrap); } else if (wrap.scrollWidth > wrap.clientWidth + 1) scrollOn(wrap);
      toggle.textContent = toCards ? "표로 보기" : "카드로 보기";
    } }, card.classList.contains("tq-cards") ? "표로 보기" : "카드로 보기");
    extra.push(toggle);
  }
  qaNote(card, record, { after: card.querySelector(".lq-hint") || wrap, extra });
}

// A wrap that changes width is read again, after the resizing has paused (§5.1).
function watch(card, wrap) {
  if (wrap.qaWatch || typeof ResizeObserver !== "function") return;
  // On page-length tables the header can stick to the page while all columns fit.
  // Another batch of rows may widen the table without changing the wrapper.
  const pageTable = card.closest(".wk-read-body,.wk-stage,.wk-preview,:is(.thread,.nc-thread) :is(.q,.answer,.basis-outputs)")
    && wrap.querySelector("table");
  let timer = 0;
  wrap.qaWatch = new ResizeObserver(() => {
    if (pageTable) wrap.classList.toggle("tq-fit", wrap.clientWidth > 0 && wrap.scrollWidth <= wrap.clientWidth);
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!wrap.isConnected) { wrap.qaWatch.disconnect(); return; }
      const now = Math.round(wrap.clientWidth);
      if (now && Math.abs(now - Number(wrap.dataset.qa || 0)) > 4) checkCards([card], true);
    }, 150);
  });
  wrap.qaWatch.observe(wrap);
  if (pageTable) wrap.qaWatch.observe(pageTable);
}

export function checkTable(card, opts = {}) {
  return checkCards([card], opts.note !== false)[0] || null;
}

// --- the entry point (§5.1) ---------------------------------------------------------------------------------------

const queue = [];
let scheduled = false;

const cardsIn = (root) => {
  const found = root.matches && root.matches(".tablecard") ? [root] : [];
  return found.concat(root.querySelectorAll ? [...root.querySelectorAll(".tablecard")] : []);
};

const arrowNodes = (root) => {
  if (!root.querySelectorAll) return [];
  const list = root.matches && root.matches("p,li,td,th") ? [root] : [];
  for (const node of root.querySelectorAll("p,li,td,th")) {
    if (!ARROW.test(node.textContent) || node.querySelector(".tq-nb")) continue;
    if (node.closest("td,th") && node.closest("td,th") !== node) continue;
    list.push(node);
  }
  return list;
};

function work(item, budget = Infinity) {
  const t0 = typeof performance !== "undefined" ? performance.now() : 0;
  const spent = () => (typeof performance !== "undefined" ? performance.now() - t0 : 0);
  if (!item.cards) { item.cards = cardsIn(item.root).filter((card) => !card.querySelector(".tablewrap[data-qa]")); item.arrows = arrowNodes(item.root); }
  while (item.arrows.length && spent() < budget) bindArrows(item.arrows.shift());
  while (item.cards.length && spent() < budget) checkCards(item.cards.splice(0, 3), item.note);
  return !item.arrows.length && !item.cards.length;
}

function slice() {
  scheduled = false;
  const t0 = performance.now();
  while (queue.length && performance.now() - t0 < SLICE_MS) {
    const item = queue[0];
    if (!item.root.isConnected) {
      queue.shift();
      if (item.tries < 20) { item.tries += 1; setTimeout(() => { queue.push(item); wake(); }, 100); }
      continue;
    }
    if (work(item, SLICE_MS - (performance.now() - t0))) queue.shift();
  }
  if (queue.length) wake();
}

function wake() {
  if (scheduled) return;
  scheduled = true;
  if (typeof requestIdleCallback === "function") requestIdleCallback(slice, { timeout: 500 });
  else setTimeout(slice, 60);
}

// `now`: run here, all of it (tests, print). `note`: false leaves the repair without the line.
export function checkIn(root, { now = false, note = true } = {}) {
  if (!root) return;
  const item = { root, note, tries: 0 };
  if (now) { work(item); return; }
  queue.push(item);
  wake();
}

// --- local display sizes, independent of Markdown and the result data -----------------------------------------
// Keep only opaque document/table keys and the dimensions the reader changed. The table
// and its listeners are not held here; switching between reading and editing rebuilds them.
const cellSizes = new Map();
const edgeTables = new WeakMap();
const bounds = (col) => col ? [56, 2400] : [26, 1600];
const sizeOf = (cell, col) => col ? cell.offsetWidth : cell.parentElement.offsetHeight;

function tableEdges(table, key, stored) {
  const head = table.tHead?.rows[0];
  if (!head || !head.cells.length || head.cells.length > 512) return;
  const cells = [...head.cells];
  const plain = table.tHead.rows.length === 1 && cells.every((c) => c.colSpan === 1 && c.rowSpan === 1);
  const old = cellSizes.get(key);
  const widths = new Map(old?.count === cells.length ? old.cols : []);
  const heights = new Map(old?.count === cells.length ? old.rows : []);
  if (!old && Array.isArray(stored)) for (const item of stored.slice(-16)) {
    if (!Array.isArray(item) || item.length !== 3 || !item.every(Number.isInteger)) continue;
    const [axis, i, px] = item;
    if ((axis !== 0 && axis !== 1) || i < 0 || i >= (axis === 0 ? cells.length : 100000)) continue;
    const [min, max] = bounds(axis === 0);
    if (px >= min && px <= max) (axis === 0 ? widths : heights).set(i, px);
  }
  let base = null, drag = null;
  table.classList.add("tq-grid");
  const cards = () => table.closest(".tq-cards");
  // Track both axes in the same recency order. A new column must survive even
  // when all sixteen previous edits were row heights, and vice versa.
  let recent = old?.count === cells.length ? old.recent : (old ? [] : stored || []);
  const save = (edge) => {
    if (edge) {
      const axis = edge.col ? 0 : 1;
      recent = recent.filter(([a, i]) => a !== axis || i !== edge.index);
      const px = (edge.col ? widths : heights).get(edge.index);
      if (px) recent.push([axis, edge.index, px]);
      recent = recent.slice(-16);
    } else recent = [];
    cellSizes.delete(key);
    if (widths.size || heights.size) cellSizes.set(key, { count: cells.length, cols: [...widths], rows: [...heights], recent });
    if (cellSizes.size > 60) cellSizes.delete(cellSizes.keys().next().value);
    table.dispatchEvent(new CustomEvent("displaychange", { bubbles: true, detail: { cells: recent } }));
  };
  const columns = () => {
    if (!plain || (widths.size && (cards() || !head.offsetWidth))) return;
    if (widths.size && !base) base = cells.map((cell) => cell.offsetWidth);
    if (!widths.size) base = null;
    let total = 0;
    cells.forEach((cell, i) => {
      const width = widths.get(i) ?? base?.[i];
      total += width || 0;
      cell.style.setProperty("--tq-col", width ? width + "px" : "");
    });
    table.style.setProperty("--tq-width", total ? total + "px" : "");
    table.classList.toggle("tq-sized", !!total);
  };
  const rowSize = (row, height) => {
    row.classList.toggle("tq-tall", !!height);
    row.style.setProperty("--tq-row", height ? height + "px" : "");
  };
  const set = (edge, value) => {
    const { col, index, cell } = edge;
    const values = col ? widths : heights;
    if (value == null) values.delete(index);
    else {
      const [min, max] = bounds(col);
      values.set(index, Math.round(Math.max(min, Math.min(max, value))));
    }
    if (col) columns(); else rowSize(cell.parentElement, values.get(index));
    edge.handle.setAttribute("aria-valuenow", String(sizeOf(cell, col)));
  };
  const handles = new WeakMap();
  function handle(cell, col, index) {
    const [min, max] = bounds(col);
    const label = (index + 1) + (col ? "열 너비" : "행 높이");
    const node = el("span", { class: col ? "tq-col-edge" : "tq-row-edge", role: "separator",
      tabindex: index === 0 ? "0" : "-1", "aria-orientation": col ? "vertical" : "horizontal",
      "aria-label": label, "aria-valuemin": min, "aria-valuemax": max,
      title: label + " 조절 · 드래그 또는 방향키 · 두 번 클릭하면 원래 크기" });
    handles.set(node, { cell, col, index, handle: node });
    cell.append(node);
  }
  function addRows(from) {
    for (let r = from; r < table.rows.length; r++) {
      const row = table.rows[r], cell = row.cells[0];
      if (heights.has(r)) rowSize(row, heights.get(r));
      if (cell && cell.rowSpan === 1) handle(cell, false, r);
    }
  }
  if (plain) cells.forEach((cell, i) => handle(cell, true, i));
  addRows(0);
  if (widths.size) columns();
  // Results may be appended in batches, and a chart table is initially hidden.
  let count = table.rows.length;
  const observer = new ResizeObserver(() => {
    if (!table.isConnected) { finish(true); return; }
    if (table.rows.length > count) { addRows(count); count = table.rows.length; }
    if (widths.size && !base && !cards()) columns();
  });
  observer.observe(table);

  // Desktop pointers can also grip the same grid line within any body cell. Touch
  // uses just the visible handles so that a swipe across the content still scrolls.
  function hit(e) {
    if (!e.target || cards()) return null;
    if (handles.has(e.target)) return handles.get(e.target);
    if (e.pointerType === "touch" || e.target.closest("a,button,input,textarea,select,[contenteditable],.wk-cellslot")) return null;
    const cell = e.target.closest("th,td");
    if (!cell || cell.closest("table") !== table) return null;
    const rect = cell.getBoundingClientRect(), row = cell.parentElement;
    if (Math.abs(e.clientY - rect.bottom) <= 4 && cell.rowSpan === 1)
      return handles.get(row.cells[0]?.querySelector(".tq-row-edge"));
    if (plain && row.cells.length === cells.length && Math.abs(e.clientX - rect.right) <= 4)
      return handles.get(cells[cell.cellIndex]?.querySelector(".tq-col-edge"));
    return null;
  }
  const stop = (e) => { e.preventDefault(); e.stopPropagation(); };
  const escape = (e) => { if (e.key === "Escape") { stop(e); finish(true); } };
  function finish(cancel) {
    if (!drag) return;
    const { edge, previous, id, moved } = drag;
    drag = null;
    document.removeEventListener("keydown", escape, true);
    window.removeEventListener("blur", abort);
    if (table.hasPointerCapture(id)) table.releasePointerCapture(id);
    edge.handle.classList.remove("tq-grabbed");
    table.removeAttribute("data-tq-grip");
    if (!moved) return;
    if (cancel) set(edge, previous); else save(edge);
  }
  const abort = () => finish(true);
  table.addEventListener("pointerdown", (e) => {
    if (drag || !e.isPrimary || e.button !== 0) return;
    const edge = hit(e);
    if (!edge) return;
    stop(e);
    const { cell, col, index } = edge;
    const start = sizeOf(cell, col);
    const rect = cell.getBoundingClientRect();
    drag = { edge, start, id: e.pointerId, at: col ? e.clientX : e.clientY,
      previous: (col ? widths : heights).get(index), scale: (col ? rect.width : rect.height) / start || 1 };
    table.setPointerCapture(e.pointerId);
    edge.handle.classList.add("tq-grabbed");
    document.addEventListener("keydown", escape, true);
    window.addEventListener("blur", abort);
  }, true);
  table.addEventListener("pointermove", (e) => {
    if (!drag) {
      const edge = hit(e);
      if (edge) table.dataset.tqGrip = edge.col ? "col" : "row";
      else table.removeAttribute("data-tq-grip");
      return;
    }
    if (e.pointerId !== drag.id) return;
    stop(e);
    const delta = (drag.edge.col ? e.clientX : e.clientY) - drag.at;
    if (delta || drag.moved) { drag.moved = true; set(drag.edge, drag.start + delta / drag.scale); }
  });
  table.addEventListener("pointerleave", () => { if (!drag) table.removeAttribute("data-tq-grip"); });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) table.addEventListener(type, (e) => {
    if (drag?.id === e.pointerId) finish(type !== "pointerup");
  });
  // A captured pointer produces a click on the table, even if the press was on a cell.
  table.addEventListener("click", (e) => { if (e.target === table || handles.has(e.target)) stop(e); }, true);
  table.addEventListener("dblclick", (e) => {
    const edge = hit(e.target === table ? { target: document.elementFromPoint(e.clientX, e.clientY),
      clientX: e.clientX, clientY: e.clientY } : e);
    if (edge) { stop(e); set(edge, null); save(edge); }
  }, true);
  table.addEventListener("focusin", (e) => {
    const edge = handles.get(e.target);
    if (edge) e.target.setAttribute("aria-valuenow", sizeOf(edge.cell, edge.col));
  });
  table.addEventListener("keydown", (e) => {
    const edge = handles.get(e.target);
    if (!edge || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
    const { cell, col, index } = edge;
    const x = { ArrowRight: 1, ArrowLeft: -1 }[e.key], y = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    const change = col ? x : y, move = col ? y : x;
    if (change) set(edge, sizeOf(cell, col) + change * (e.shiftKey ? 1 : 8));
    else if (move) {
      const i = index + move;
      const next = col ? cells[i]?.querySelector(".tq-col-edge") : table.rows[i]?.querySelector(".tq-row-edge");
      if (next) { e.target.tabIndex = -1; next.tabIndex = 0; next.focus(); }
    } else if (["Delete", "Backspace", "Home"].includes(e.key)) set(edge, null);
    else return;
    stop(e);
    if (!move) save(edge);
  }, true);
  edgeTables.set(table, () => {
    finish(true);
    widths.clear();
    for (const i of heights.keys()) if (table.rows[i]) rowSize(table.rows[i], null);
    heights.clear();
    columns();
    save();
  });
}

if (typeof document !== "undefined" && document.addEventListener) {
  document.addEventListener("displayready", (e) => {
    const host = e.target, key = host.dataset.displayKey;
    if (!key || !host.matches(".tablecard,.tablewrap,.ch-tablewrap")) return;
    const table = host.querySelector("table");
    if (table && !edgeTables.has(table)) tableEdges(table, key, e.detail?.cells);
  });
  document.addEventListener("displayreset", (e) => {
    if (e.target.matches(".tablecard,.tablewrap,.ch-tablewrap")) edgeTables.get(e.target.querySelector("table"))?.();
  }, true);
}
