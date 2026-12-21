// Schedule blocks in a note (design boards): the grammar of a ```kanban / ```timeline fence, read and edited as text.
// The twin of askdb/schedule.py, rule by rule (tests/schedule_cases.json holds the cases both must pass). No DOM and no
// clock: this module runs in a bare JavaScript engine, `today` is always an argument. The text is the truth: parse() keeps
// every line as written and serialise(parse(x)) is x byte for byte; an edit is a text operation that rewrites only the
// lines it names. Regular expressions use explicit ASCII classes, as the Python twin does.
export const LANGS = ["kanban", "timeline"];
export const LIMITS = { items: 500, sections: 20, checks: 20, body: 200000, line: 2000 };
const MAX_LINE = LIMITS.line;
const KEYS = { 제목: "title", title: "title", 보기: "view", view: "view", 단위: "zoom", zoom: "zoom", 완료: "done", done: "done" };
const KEY_ORDER = ["title", "view", "zoom", "done"];
const KEY_WORD = { title: "제목", view: "보기", zoom: "단위", done: "완료" };
const VIEWS = { 보드: "board", board: "board", kanban: "board", 칸반: "board", 타임라인: "timeline", timeline: "timeline", 간트: "timeline", gantt: "timeline", 표: "table", table: "table" };
const VIEW_WORD = { board: "보드", timeline: "타임라인", table: "표" };
const ZOOMS = { 일: "day", day: "day", 주: "week", week: "week", 월: "month", month: "month", 분기: "quarter", quarter: "quarter" };
const ZOOM_WORD = { day: "일", week: "주", month: "월", quarter: "분기" };
const PRIORITIES = { 높음: "high", 보통: "mid", 낮음: "low", high: "high", mid: "mid", low: "low", 긴급: "high" };
const PRIORITY_WORD = { high: "높음", mid: "보통", low: "낮음" };
const DONE_NAMES = ["완료", "끝", "done"];
const ID_CLASS = "[A-Za-z0-9가-힣_-]";
const own = (table, key) => (Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined);

const ID = new RegExp(`^${ID_CLASS}{1,24}$`);
const SECTION = /^#{1,3}[ \t]+/;
const BRACKET = /^\[([^[\]]+)\][ \t]*$/;
const ITEM = /^[-*][ \t]+/;
const BOX = /^\[([ xX])\](?:[ \t]+|$)/;
const MILE = /^(?:◆|<>)(?:[ \t]+|$)/;
const CHECK = /^[-*][ \t]+\[([ xX])\](?:[ \t]+|$)/;
const NOTE = /^메모[ \t]*:[ \t]*/;
const LINK_LINE = /^\[\[([^[\]]{1,200})\]\][ \t]*$/;
const LINK = /^\[\[([^[\]]{1,200})\]\]$/;
const AFTER = new RegExp(`^<\\^(${ID_CLASS}{1,24})$`);
const DATE = /^([0-9]{4}-[0-9]{2}-[0-9]{2})(?:~([0-9]{4}-[0-9]{2}-[0-9]{2}))?$/;
const ISO = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/;
const PERCENT = /^([0-9]{1,3})%$/;

// ---- small text helpers (the same words in schedule.py) -------------------------------------------------------------

const isSp = (c) => c === " " || c === "\t";
const alow = (text) => text.replace(/[A-Z]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 32));
const cps = (text) => (text.length > 40 ? Array.from(text) : null);
const cpLen = (text) => (cps(text) ? cps(text).length : text.length);
const cpHead = (text, n) => (cpLen(text) > n ? Array.from(text).slice(0, n).join("") : text);
function trim(text) {
  let a = 0, b = text.length;
  while (a < b && isSp(text[a])) a++;
  while (b > a && isSp(text[b - 1])) b--;
  return text.slice(a, b);
}
const oneLine = (text) => trim(String(text ?? "").replace(/[\r\n\u2028\u2029]/g, " "));
const blank = (text) => { for (let i = 0; i < text.length; i++) if (!isSp(text[i])) return false; return true; };
function lead(text) {
  let width = 0, i = 0;
  while (i < text.length && isSp(text[i])) { width += text[i] === "\t" ? 4 : 1; i++; }
  return [width, i];
}
const splitWords = (text) => text.split(/\s+/).filter(Boolean);

// ---- days: whole-day arithmetic on day numbers (days since 1970-01-01), no clock, no zone ---------------------------

const floorDiv = (a, b) => Math.floor(a / b);
function fromCivil(y, m, d) {
  y -= m <= 2 ? 1 : 0;
  const era = floorDiv(y, 400), yoe = y - era * 400;
  const doy = floorDiv(153 * (m + (m > 2 ? -3 : 9)) + 2, 5) + d - 1;
  return era * 146097 + yoe * 365 + floorDiv(yoe, 4) - floorDiv(yoe, 100) + doy - 719468;
}
function toCivil(n) {
  n += 719468;
  const era = floorDiv(n, 146097), doe = n - era * 146097;
  const yoe = floorDiv(doe - floorDiv(doe, 1460) + floorDiv(doe, 36524) - floorDiv(doe, 146096), 365);
  const doy = doe - (365 * yoe + floorDiv(yoe, 4) - floorDiv(yoe, 100));
  const mp = floorDiv(5 * doy + 2, 153), d = doy - floorDiv(153 * mp + 2, 5) + 1, m = mp + (mp < 10 ? 3 : -9);
  return [yoe + era * 400 + (m <= 2 ? 1 : 0), m, d];
}
const pad = (n, width = 2) => String(n).padStart(width, "0");

export function validDate(text) {
  const found = typeof text === "string" ? ISO.exec(text) : null;
  if (!found) return false;
  const y = Number(found[1]), m = Number(found[2]), d = Number(found[3]);
  if (y < 1900 || y > 2199 || m < 1 || m > 12) return false;
  const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0);
  const most = m === 2 ? (leap ? 29 : 28) : [4, 6, 9, 11].includes(m) ? 30 : 31;
  return d >= 1 && d <= most;
}
// "2026-03-20" -> day number; null when it is not a real date of the years 1900-2199.
export const dayNumber = (text) => (validDate(text) ? fromCivil(Number(text.slice(0, 4)), Number(text.slice(5, 7)), Number(text.slice(8, 10))) : null);
export const dayOf = (n) => { const [y, m, d] = toCivil(n); return `${pad(y, 4)}-${pad(m)}-${pad(d)}`; };
export const ymd = (n) => toCivil(n);
export const weekday = (n) => (((n + 3) % 7) + 7) % 7;   // Monday = 0

// ---- tokens ----------------------------------------------------------------------------------------------------------

// The words of `s` from `start` as [a, b]; a [[link]] is one word, even with spaces inside.
function words(s, start) {
  const out = [], n = s.length;
  let i = start, noClose = false;
  while (i < n) {
    while (i < n && isSp(s[i])) i++;
    if (i >= n) break;
    const a = i;
    let j = i;
    if (!noClose && s[a] === "[" && s[a + 1] === "[") {
      const close = s.indexOf("]]", a + 2);
      if (close === -1) noClose = true; else j = close + 2;
    }
    while (j < n && !isSp(s[j])) j++;
    out.push([a, j]);
    i = j;
  }
  return out;
}

// [kind, value] when the word is a trailing token, else null.
function token(w) {
  const c = w[0], n = cpLen(w);
  if (c === "@") return n >= 2 && n <= 41 ? ["assignee", w.slice(1)] : null;
  if (c === "#") return n >= 2 && n <= 31 ? ["label", w.slice(1)] : null;
  if (c === "^") return ID.test(w.slice(1)) ? ["id", w.slice(1)] : null;
  if (c === "<") { const f = AFTER.exec(w); return f ? ["after", f[1]] : null; }
  if (c === "!") { const k = own(PRIORITIES, alow(w.slice(1))); return k ? ["priority", k] : null; }
  if (c === "[") { const f = LINK.exec(w); return f && trim(f[1]) ? ["link", trim(f[1])] : null; }
  if (c >= "0" && c <= "9") {
    let f = PERCENT.exec(w);
    if (f) return Number(f[1]) <= 100 ? ["progress", Number(f[1])] : null;
    f = DATE.exec(w);
    if (f && validDate(f[1]) && (f[2] === undefined || validDate(f[2]))) return ["date", [f[1], f[2] ?? null]];
  }
  return null;
}
const tokenLike = (word) => !!word && token(word) !== null;

// A token-like word written with a leading backslash shows without it.
function unescape(title) {
  const out = [];
  let last = 0;
  for (const [a, b] of words(title, 0)) {
    if (title[a] === "\\" && tokenLike(title.slice(a + 1, b))) { out.push(title.slice(last, a), title.slice(a + 1, b)); last = b; }
  }
  out.push(title.slice(last));
  return out.join("");
}

// The title as one line, the trailing words that would read as tokens written with a backslash.
function escape(title) {
  const text = oneLine(title), ws = words(text, 0);
  let k = ws.length;
  const marks = [];
  while (k > 0 && tokenLike(text.slice(ws[k - 1][0], ws[k - 1][1]))) { marks.push(ws[k - 1][0]); k--; }
  const out = [];
  let last = 0;
  for (const a of marks.reverse()) { out.push(text.slice(last, a), "\\"); last = a; }
  out.push(text.slice(last));
  return out.join("");
}

// ---- the model -------------------------------------------------------------------------------------------------------

const newItem = (line, section) => withViews({ line, last: line, section, indent: 0, title: "", shown: "", checked: null, milestone: false, assignees: [], labels: [],
  start: null, end: null, priority: null, progress: null, id: null, after: [], link: null, subs: [], warn: [], toks: [], bulletEnd: 0, box: -1, boxEnd: 0,
  mile: null, textStart: 0, titleSpan: [0, 0], linkAt: null });
// `checks` and `notes` as the views read them (the sub-lines of each kind); `title` is the title as shown.
function withViews(it) {
  Object.defineProperty(it, "checks", { get: () => it.subs.filter((s) => s.kind === "check"), enumerable: false });
  Object.defineProperty(it, "notes", { get: () => it.subs.filter((s) => s.kind === "note").map((s) => s.text), enumerable: false });
  return it;
}
const checksOf = (it) => it.subs.filter((s) => s.kind === "check");
const notesOf = (it) => it.subs.filter((s) => s.kind === "note");

function split(body) {
  const parts = body.split("\n");
  return parts.map((part, n) => (n === parts.length - 1 ? [part, ""] : part.endsWith("\r") ? [part.slice(0, -1), "\r\n"] : [part, "\n"]));
}
const join = (rows) => rows.map(([t, e]) => t + e).join("");
export const serialise = (model) => join(model.rows);

// parse(body, lang) -> model. Total: any text gives a model; every line is kept.
export function parse(body, lang = "kanban") {
  body = typeof body === "string" ? body : "";
  const m = { lang: LANGS.includes(lang) ? lang : "kanban", form: "native", rows: split(body), meta: { title: null, view: null, zoom: null, done: null },
    metas: [], sections: [], items: [], unknown: [], skip: [], body };
  let cur = null, inMeta = true;
  m.rows.forEach(([s], n) => {
    if (blank(s)) { cur = null; return; }
    const [width, i] = lead(s);
    if (cur !== null && width >= cur.indent + 2) { sub(m, cur, n, s, i); return; }
    cur = null;
    if (cpLen(s) > MAX_LINE || width > 3) { m.unknown.push(n); return; }
    const rest = s.slice(i);
    let found = SECTION.exec(rest);
    if (found && trim(rest.slice(found[0].length))) {
      const name = trim(rest.slice(found[0].length)), a = i + found[0].length;
      m.sections.push({ name, line: n, a, b: a + name.length, done: false });
      inMeta = false;
      return;
    }
    found = BRACKET.exec(rest);
    if (found && trim(found[1])) {
      const name = trim(found[1]), a = i + 1 + (found[1].length - found[1].replace(/^[ \t]+/, "").length);
      m.sections.push({ name, line: n, a, b: a + name.length, done: false });
      inMeta = false;
      return;
    }
    if (ITEM.test(rest)) {
      cur = readItem(m, n, s, i, width);
      m.items.push(cur);
      inMeta = false;
      return;
    }
    if (inMeta) {
      const meta = readMeta(m, n, s, i);
      if (meta) { m.metas.push(meta); return; }
    }
    m.unknown.push(n);
  });
  finish(m);
  return m;
}

function readMeta(m, n, s, i) {
  const colon = s.indexOf(":", i);
  if (colon === -1) return null;
  const key = own(KEYS, alow(trim(s.slice(i, colon))));
  if (key === undefined || m.metas.some((x) => x.key === key)) return null;
  let a = colon + 1;
  while (a < s.length && isSp(s[a])) a++;
  let b = s.length;
  while (b > a && isSp(s[b - 1])) b--;
  return { key, line: n, a, b, value: s.slice(a, b) };
}

function sub(m, it, n, s, i) {
  it.last = n;
  const rest = s.slice(i);
  if (cpLen(s) > MAX_LINE) { it.subs.push({ kind: "unknown", line: n, text: s, done: false, box: -1, a: 0, b: 0 }); m.unknown.push(n); return; }
  let found = CHECK.exec(rest);
  const end = (a) => { let b = s.length; while (b > a && isSp(s[b - 1])) b--; return b; };
  if (found) {
    const a = i + found[0].length, b = end(a);
    it.subs.push({ kind: "check", line: n, text: s.slice(a, b), done: found[1] === "x" || found[1] === "X", box: i + rest.indexOf("[") + 1, a, b });
    return;
  }
  found = NOTE.exec(rest);
  if (found) {
    const a = i + found[0].length, b = end(a);
    it.subs.push({ kind: "note", line: n, text: s.slice(a, b), done: false, box: -1, a, b });
    return;
  }
  found = LINK_LINE.exec(rest);
  if (found && it.link === null && trim(found[1])) {
    const a = i + 2, inner = found[1], pre = inner.length - inner.replace(/^[ \t]+/, "").length;
    it.link = trim(inner);
    it.linkAt = ["sub", n, a + pre, a + pre + it.link.length];
    return;
  }
  it.subs.push({ kind: "unknown", line: n, text: s, done: false, box: -1, a: 0, b: 0 });
  m.unknown.push(n);
}

function readItem(m, n, s, i, width) {
  const it = newItem(n, m.sections.length - 1);
  it.indent = width;
  let pos = i + ITEM.exec(s.slice(i))[0].length;
  it.bulletEnd = pos;
  let found = BOX.exec(s.slice(pos));
  if (found) { it.checked = found[1] === "x" || found[1] === "X"; it.box = pos + 1; pos += found[0].length; }
  it.boxEnd = pos;
  found = MILE.exec(s.slice(pos));
  if (found) { it.milestone = true; it.mile = [pos, pos + found[0].length]; pos += found[0].length; }
  it.textStart = pos;
  const ws = words(s, pos), got = [];
  let k = ws.length;
  while (k > 0) {
    const [a, b] = ws[k - 1], tok = token(s.slice(a, b));
    if (tok === null) break;
    got.push([tok, a, b]);
    k--;
  }
  const end = k > 0 ? ws[k - 1][1] : pos;
  it.titleSpan = [pos, end];
  it.title = s.slice(pos, end);
  it.shown = unescape(it.title);
  it.title = it.shown;
  const taken = new Set(), warn = [], links = [];
  for (const [[kind, value], a, b] of got) {   // nearest the end first
    const tok = { kind, a, b, extra: false };
    it.toks.push(tok);
    if (kind === "date" || kind === "priority" || kind === "progress" || kind === "id") {
      if (taken.has(kind)) { tok.extra = true; warn.push("repeat"); continue; }
      taken.add(kind);
    }
    if (kind === "date") { if (value[1] !== null) { it.start = value[0]; it.end = value[1]; } else { it.start = null; it.end = value[0]; } } else if (kind === "priority") it.priority = value;
    else if (kind === "progress") it.progress = value;
    else if (kind === "id") it.id = value;
    else if (kind === "assignee") it.assignees.unshift(value);
    else if (kind === "label") it.labels.unshift(value);
    else if (kind === "after") it.after.unshift(value);
    else {
      links.push(tok);
      it.link = value;
      const inner = s.slice(a + 2, b - 2), pre = inner.length - inner.replace(/^[ \t]+/, "").length;
      it.linkAt = ["tok", a + 2 + pre, a + 2 + pre + value.length];
    }
  }
  for (const tok of links.slice(0, -1)) { tok.extra = true; warn.push("repeat"); }
  it.toks.reverse();
  if (it.start !== null && it.end !== null && it.end < it.start) warn.push("range");
  for (const w of warn) if (!it.warn.includes(w)) it.warn.push(w);
  return it;
}

// Meta values, the done section, the foreign forms.
function finish(m) {
  for (const meta of m.metas) {
    if (meta.key === "title") m.meta.title = meta.value || null;
    else if (meta.key === "view") m.meta.view = own(VIEWS, alow(meta.value)) ?? null;
    else if (meta.key === "zoom") m.meta.zoom = own(ZOOMS, alow(meta.value)) ?? null;
    else m.meta.done = meta.value || null;
  }
  if (!m.sections.length && !m.metas.length) {
    if (readTable(m)) { /* a table */ } else if (m.items.length && m.items.every((it) => it.checked !== null)
      && m.unknown.every((n) => m.items.some((it) => it.line <= n && n <= it.last))) {
      m.form = "tasks";
      m.sections = [{ name: "할 일", line: -1, a: 0, b: 0, done: false }, { name: "완료", line: -1, a: 0, b: 0, done: false }];
      for (const it of m.items) it.section = it.checked ? 1 : 0;
    }
  }
  markDone(m);
}

function markDone(m) {
  for (const s of m.sections) s.done = false;
  const names = m.sections.map((s) => alow(trim(s.name)));
  const wanted = m.meta.done ? alow(m.meta.done) : null;
  let pick = wanted !== null && names.includes(wanted) ? names.indexOf(wanted) : names.findIndex((x) => DONE_NAMES.includes(x));
  if (pick < 0) pick = null;
  if (pick !== null) m.sections[pick].done = true;
}

// ---- foreign bodies: a Markdown table ----------------------------------------------------------------------------------

const RULE_CELL = /^:?-+:?$/;
const HEADS = [["title", ["제목", "이름", "작업", "할 일", "항목"]], ["section", ["상태", "열", "묶음", "그룹", "구분"]], ["assignees", ["담당", "담당자"]],
  ["labels", ["라벨", "태그"]], ["start", ["시작", "시작일"]], ["end", ["끝", "종료", "마감", "마감일", "기한"]], ["priority", ["우선순위"]], ["progress", ["진행", "진행률"]]];

function cellsOf(line) {
  let text = trim(line);
  if (text.startsWith("|")) text = text.slice(1);
  const out = [];
  let cur = "", i = 0;
  while (i < text.length) {
    const c = text[i];
    if (c === "\\" && i + 1 < text.length && text[i + 1] === "|") { cur += "|"; i += 2; continue; }
    if (c === "|") { out.push(cur); cur = ""; } else cur += c;
    i++;
  }
  if (!out.length || !blank(cur) || text.endsWith("\\|")) out.push(cur);
  return out.map(trim);
}

function readTable(m) {
  const filled = [];
  m.rows.forEach(([s], n) => { if (!blank(s)) filled.push(n); });
  if (filled.length < 2 || filled[1] !== filled[0] + 1) return false;
  const headLine = m.rows[filled[0]][0], ruleLine = m.rows[filled[1]][0];
  if (lead(headLine)[0] > 3 || lead(ruleLine)[0] > 3 || cpLen(headLine) > MAX_LINE || !headLine.includes("|")) return false;
  const head = cellsOf(headLine), rule = cellsOf(ruleLine);
  if (head.length !== rule.length || !rule.every((c) => RULE_CELL.test(c))) return false;
  const kinds = head.map((name) => {
    const key = alow(name).split(" ").filter(Boolean).join(" ");
    const hit = HEADS.find(([, list]) => list.includes(key));
    return hit ? hit[0] : null;
  });
  if (!kinds.includes("title")) { const k = kinds.findIndex((x) => x === null); kinds[k >= 0 ? k : 0] = "title"; }
  let last = filled[1];
  m.items = []; m.sections = []; m.unknown = []; m.skip = [filled[0], filled[1]];
  const names = [];
  let n = filled[1] + 1;
  while (n < m.rows.length && !blank(m.rows[n][0]) && m.rows[n][0].includes("|") && cpLen(m.rows[n][0]) <= MAX_LINE) {
    const cells = cellsOf(m.rows[n][0]), it = newItem(n, -1);
    const note = (k, value) => it.subs.push({ kind: "note", line: n, text: `${head[k]}: ${value}`, done: false, box: -1, a: 0, b: 0 });
    kinds.forEach((kind, k) => {
      const value = k < cells.length ? cells[k] : "";
      if (kind === null && value) note(k, value);
      else if (kind === "title") { it.title = value; it.shown = value; } else if (kind === "section") {
        if (value) { if (!names.includes(value)) names.push(value); it.section = names.indexOf(value); }
      } else if (kind === "assignees" || kind === "labels") {
        const cut = kind === "assignees" ? "@" : "#";
        for (let word of value.split(/[,，、;/ \t]+/)) {
          if (word.startsWith(cut)) word = word.slice(1);
          if (word) it[kind].push(cpHead(splitWords(word).join("_"), kind === "assignees" ? 40 : 30));
        }
      } else if (kind === "start" || kind === "end") {
        if (!value) return;
        if (validDate(value)) it[kind] = value; else note(k, value);
      } else if (kind === "priority") {
        if (!value) return;
        const got = own(PRIORITIES, alow(value));
        if (got) it.priority = got; else note(k, value);
      } else if (kind === "progress") {
        if (!value) return;
        const f = /^([0-9]{1,3})%?$/.exec(value);
        if (f && Number(f[1]) <= 100) it.progress = Number(f[1]); else note(k, value);
      }
    });
    m.items.push(it);
    last = n;
    n++;
  }
  m.sections = names.map((name) => ({ name, line: -1, a: 0, b: 0, done: false }));
  m.unknown = [];
  m.rows.forEach(([s], k) => { if (!blank(s) && !m.skip.includes(k) && !(filled[1] < k && k <= last)) m.unknown.push(k); });
  m.form = "table";
  return true;
}

// ---- the JSON both languages produce ---------------------------------------------------------------------------------

export function plain(m) {
  return { lang: m.lang, form: m.form, meta: { ...m.meta },
    sections: m.sections.map((s) => ({ name: s.name, line: s.line, done: s.done })),
    items: m.items.map((it) => ({ line: it.line, last: it.last, section: it.section, title: it.shown, checked: it.checked, milestone: it.milestone,
      assignees: [...it.assignees], labels: [...it.labels], start: it.start, end: it.end, priority: it.priority, progress: it.progress, id: it.id,
      after: [...it.after], link: it.link, checks: checksOf(it).map((s) => ({ line: s.line, done: s.done, text: s.text })),
      notes: notesOf(it).map((s) => s.text), warn: [...it.warn] })),
    unknown: [...m.unknown] };
}

export const overLimit = (m) => m.items.length > LIMITS.items || m.sections.length > LIMITS.sections || m.body.length > LIMITS.body
  || m.items.some((it) => checksOf(it).length > LIMITS.checks);

// ---- derived (never stored) --------------------------------------------------------------------------------------------

export const done = (m, it) => it.checked === true || it.progress === 100 || (it.section >= 0 && it.section < m.sections.length && m.sections[it.section].done);
export const isDone = done;
// [first day, last day] as day numbers: a single date is one day, a range with end < start is the one day of its start.
export function span(it) {
  if (it.end === null && it.start === null) return null;
  if (it.end === null) { const a = dayNumber(it.start); return [a, a]; }
  if (it.start === null) { const a = dayNumber(it.end); return [a, a]; }
  const a = dayNumber(it.start), b = dayNumber(it.end);
  return b < a ? [a, a] : [a, b];
}
// `today`: "YYYY-MM-DD" or null (never read from the clock).
export function status(m, it, today = null) {
  if (m.lang === "kanban") return it.section >= 0 ? m.sections[it.section].name : "미분류";
  if (done(m, it)) return "완료";
  const now = span(it), t = today ? dayNumber(today) : null;
  if ((it.progress || 0) > 0 || (t !== null && now !== null && now[0] <= t && t <= now[1])) return "진행 중";
  return "예정";
}
export function overdue(m, it, today) {
  const now = span(it), t = today ? dayNumber(today) : null;
  return t !== null && now !== null && now[1] < t && !done(m, it);
}

// The label colour: FNV-1a 32 over the UTF-8 bytes, mod 8, 1-8 (dashobj.js fnv, dash_objects.fnv).
export function labelTone(label) {
  let hash = 0x811c9dc5;
  const feed = (byte) => { hash = Math.imul(hash ^ byte, 0x01000193) >>> 0; };
  const source = String(label);
  for (let i = 0; i < source.length; i++) {
    let code = source.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < source.length) {
      const low = source.charCodeAt(i + 1);
      if (low >= 0xdc00 && low <= 0xdfff) { code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00); i++; }
    }
    if (code >= 0xd800 && code <= 0xdfff) code = 0xfffd;
    if (code < 0x80) feed(code);
    else if (code < 0x800) { feed(0xc0 | (code >> 6)); feed(0x80 | (code & 63)); } else if (code < 0x10000) { feed(0xe0 | (code >> 12)); feed(0x80 | ((code >> 6) & 63)); feed(0x80 | (code & 63)); } else { feed(0xf0 | (code >> 18)); feed(0x80 | ((code >> 12) & 63)); feed(0x80 | ((code >> 6) & 63)); feed(0x80 | (code & 63)); }
  }
  return (hash % 8) + 1;
}

// ---- canonical form --------------------------------------------------------------------------------------------------

function tailTokens(it) {
  const out = [];
  if (it.link) out.push(`[[${it.link}]]`);
  out.push(...it.assignees.map((a) => `@${a}`), ...it.labels.map((x) => `#${x}`));
  if (it.end !== null || it.start !== null) {
    const end = it.end !== null ? it.end : it.start;
    out.push(it.start !== null && it.end !== null ? `${it.start}~${end}` : end);
  }
  if (it.priority) out.push(`!${PRIORITY_WORD[it.priority]}`);
  if (it.progress !== null) out.push(`${it.progress}%`);
  if (it.id) out.push(`^${it.id}`);
  out.push(...it.after.map((x) => `<^${x}`));
  return out;
}

function itemText(it, indent = 0) {
  let head = `${" ".repeat(indent)}- `;
  if (it.checked !== null) head += it.checked ? "[x] " : "[ ] ";
  if (it.milestone) head += "◆ ";
  const title = escape(it.shown);
  return head + [...(title ? [title] : []), ...tailTokens(it)].join(" ");
}

// The body in canonical form (design 1.6). Lines that were not understood go to the end as written.
export function canonical(m) {
  const out = [];
  for (const key of KEY_ORDER) {
    const value = m.meta[key];
    if (value) out.push(`${KEY_WORD[key]}: ${key === "view" ? VIEW_WORD[value] : key === "zoom" ? ZOOM_WORD[value] : oneLine(value)}`);
  }
  const put = (it) => {
    out.push(itemText(it));
    for (const s of it.subs) {
      if (s.kind === "check") out.push(`  - [${s.done ? "x" : " "}] ${oneLine(s.text)}`);
      else if (s.kind === "note") out.push(`  메모: ${oneLine(s.text)}`);
      else out.push(s.text);
    }
  };
  m.items.filter((x) => x.section < 0).forEach(put);
  m.sections.forEach((sec, k) => {
    out.push(`## ${oneLine(sec.name)}`);
    m.items.filter((x) => x.section === k).forEach(put);
  });
  for (const n of m.unknown) if (!m.items.some((it) => it.line <= n && n <= it.last)) out.push(m.rows[n][0]);
  return out.join("\n");
}

// The order in which canonical() writes the items: indexes of `m.items` (the unnamed section first, then each section).
export function canonicalOrder(m) {
  const order = [];
  m.items.forEach((it, i) => { if (it.section < 0) order.push(i); });
  m.sections.forEach((_, k) => m.items.forEach((it, i) => { if (it.section === k) order.push(i); }));
  return order;
}

const nameOf = (value, most) => {
  const text = String(value ?? "").split(/[ \t\r\n\u2028\u2029]+/).filter(Boolean).join("_");
  return text ? cpHead(text.replace(/^[@#]+/, ""), most) : "";
};
function linkOf(value) {
  if (typeof value !== "string") return null;
  const text = trim(Array.from(value, (c) => (c === "\r" || c === "\n" || c === "[" || c === "]" ? " " : c)).join(""));
  return cpHead(text, 200) || null;
}

// The canonical lines of a new item from the keys of a plain() item.
export function itemLines(fields) {
  const it = newItem(0, 0);
  it.shown = oneLine(fields.title);
  it.checked = typeof fields.checked === "boolean" ? fields.checked : null;
  it.milestone = !!fields.milestone;
  it.assignees = (fields.assignees || []).map((v) => nameOf(v, 40)).filter(Boolean);
  it.labels = (fields.labels || []).map((v) => nameOf(v, 30)).filter(Boolean);
  const { start, end } = fields;
  it.start = validDate(start) ? start : null;
  it.end = validDate(end) ? end : null;
  if (it.end === null && it.start !== null) { it.end = it.start; it.start = null; }
  it.priority = own(PRIORITY_WORD, fields.priority) ? fields.priority : null;
  const p = fields.progress;
  it.progress = Number.isInteger(p) && p >= 0 && p <= 100 ? p : null;
  it.id = typeof fields.id === "string" && ID.test(fields.id) ? fields.id : null;
  it.after = (fields.after || []).filter((x) => typeof x === "string" && ID.test(x));
  it.link = linkOf(fields.link);
  const lines = [itemText(it)];
  for (const row of fields.checks || []) if (row && typeof row === "object") lines.push(`  - [${row.done ? "x" : " "}] ${oneLine(row.text)}`);
  for (const text of fields.notes || []) if (oneLine(text)) lines.push(`  메모: ${oneLine(text)}`);
  return lines;
}
export const itemLine = (fields, indent = "") => `${indent}${itemLines(fields)[0]}`;

// ---- edits -------------------------------------------------------------------------------------------------------------

const isHigh = (c) => c >= 0xd800 && c <= 0xdbff;
const isLow = (c) => c >= 0xdc00 && c <= 0xdfff;
// The smallest replacement that turns `a` into `b` ({at, del: the text taken out, ins}), never between the halves of a pair.
export function diff(a, b) {
  if (a === b) return null;
  const most = Math.min(a.length, b.length);
  let start = 0;
  while (start < most && a.charCodeAt(start) === b.charCodeAt(start)) start++;
  if (start > 0 && isHigh(a.charCodeAt(start - 1))) start--;
  let end = 0;
  while (end < most - start && a.charCodeAt(a.length - 1 - end) === b.charCodeAt(b.length - 1 - end)) end++;
  if (end > 0 && isLow(a.charCodeAt(a.length - end))) end--;
  return { at: start, del: a.slice(start, a.length - end), ins: b.slice(start, b.length - end) };
}

const fix = (rows, nl) => {
  if (!rows.length) return [["", ""]];
  rows.forEach((row, k) => { row[1] = k === rows.length - 1 ? "" : row[1] || nl; });
  return rows;
};
const nlOf = (m) => (m.rows.length > 1 && m.rows[0][1] === "\r\n" ? "\r\n" : "\n");

// edit(model, op) -> {at, del, ins} over the body, or null (nothing to change). A foreign body is replaced whole by the
// canonical body after the edit, except for ticking a box of a task list. `op.item` counts the items of `model.items`.
export function edit(m, op) {
  if (!op || typeof op !== "object" || Array.isArray(op)) return null;
  const old = serialise(m), kind = op.kind;
  const direct = m.form === "native" || (m.form === "tasks" && kind === "set" && op.field === "checked" && typeof op.value === "boolean");
  if (direct) {
    const next = applyOp(m, op);
    return next === null ? null : diff(old, next);
  }
  const base = parse(canonical(m), m.lang), order = canonicalOrder(m);
  op = { ...op };   // the op's item numbers are the model's; the canonical body lists the items by section
  for (const key of ["item", "before"]) {
    if (Number.isInteger(op[key]) && (key === "item" || op[key] >= 0)) {
      if (!order.includes(op[key])) return null;
      op[key] = order.indexOf(op[key]);
    }
  }
  let next = applyOp(base, op);
  if (next === null) return null;
  if (nlOf(m) === "\r\n") next = next.replace(/\n/g, "\r\n");
  return next === old ? null : { at: 0, del: old, ins: next };
}

function applyOp(m, op) {
  const func = own(OPS, op.kind);
  if (func === undefined) return null;
  let got;
  try {
    got = func(m, m.rows.map((r) => [...r]), op);
  } catch (error) {
    if (error instanceof RangeError || error instanceof TypeError || error === BAD) return null;
    throw error;
  }
  if (got === null) return null;
  const next = join(fix(got, nlOf(m)));
  return next === serialise(m) ? null : next;
}

const BAD = Symbol("bad");
const itemOf = (m, op) => { const k = op.item; if (!Number.isInteger(k) || k < 0 || k >= m.items.length) throw BAD; return m.items[k]; };
function dest(m, section, before) {
  if (!Number.isInteger(section) || section < -1 || section >= m.sections.length) throw BAD;
  if (Number.isInteger(before) && before >= 0 && before < m.items.length && m.items[before].section === section) return m.items[before].line;
  const inside = m.items.filter((it) => it.section === section).map((it) => it.last);
  if (inside.length) return Math.max(...inside) + 1;
  if (section >= 0) return m.sections[section].line + 1;
  return Math.max(-1, ...m.metas.map((x) => x.line)) + 1;
}

function opMove(m, rows, op) {
  const it = itemOf(m, op), where = dest(m, op.section, op.before);
  if (where >= it.line && where <= it.last + 1) return null;
  const moved = rows.slice(it.line, it.last + 1), rest = [...rows.slice(0, it.line), ...rows.slice(it.last + 1)];
  const d = where <= it.line ? where : where - moved.length;
  return [...rest.slice(0, d), ...moved, ...rest.slice(d)];
}

// Applies [a, b, ins] edits to `text`, the last first.
function put(text, edits) {
  for (const [a, b, ins] of [...edits].sort((x, y) => y[0] - x[0] || y[1] - x[1])) text = text.slice(0, a) + ins + text.slice(b);
  return text;
}
function endPos(s) { let b = s.length; while (b > 0 && isSp(s[b - 1])) b--; return b; }

function opDates(m, rows, op) {
  const it = itemOf(m, op);
  let { start, end } = op;
  if ((start !== null && start !== undefined && !validDate(start)) || (end !== null && end !== undefined && !validDate(end))) return null;
  start = start ?? null;
  end = end ?? null;
  if (end === null && start !== null) { end = start; start = null; }
  const text = rows[it.line][0], tok = it.toks.find((t) => t.kind === "date" && !t.extra);
  const next = end === null ? null : start !== null ? `${start}~${end}` : end;
  let edits;
  if (tok) edits = [tokenEdit(text, it, tok, next)];
  else if (next === null) return null;
  else edits = [[endPos(text), endPos(text), ` ${next}`]];
  rows[it.line][0] = put(text, edits);
  return rows;
}

// Replaces a token's characters, or removes it with the one space before it.
function tokenEdit(text, it, tok, next) {
  if (next !== null) return [tok.a, tok.b, next];
  if (tok.a > it.textStart) return [tok.a - 1, tok.b, ""];
  return [tok.a, tok.b + (tok.b < text.length && isSp(text[tok.b]) ? 1 : 0), ""];
}

function multi(m, rows, it, kind, texts) {
  const line = rows[it.line][0], have = it.toks.filter((t) => t.kind === kind && !t.extra), edits = [];
  have.forEach((tok, k) => edits.push(tokenEdit(line, it, tok, k < texts.length ? texts[k] : null)));
  if (texts.length > have.length) { const end = endPos(line); edits.push([end, end, ` ${texts.slice(have.length).join(" ")}`]); }
  rows[it.line][0] = put(line, edits.filter((e) => line.slice(e[0], e[1]) !== e[2]));
  return rows;
}

function opSet(m, rows, op) {
  const it = itemOf(m, op), field = op.field, value = op.value, line = rows[it.line][0];
  if (field === "title") {
    const next = escape(value);
    const [a, b] = it.titleSpan, first = it.toks.length ? it.toks[0] : null;
    let edits;
    if (a === b) {
      if (!next) return null;
      edits = [[a, a, next + (first !== null && first.a === a ? " " : "")]];
    } else if (!next) edits = [[a, first !== null ? first.a : b, ""]];
    else edits = [[a, b, next]];
    rows[it.line][0] = put(line, edits);
    return rows;
  }
  if (field === "checked") {
    if (value !== null && value !== undefined && typeof value !== "boolean") return null;
    const v = value ?? null;
    let edits;
    if (it.box >= 0) edits = v !== null ? [[it.box, it.box + 1, v ? "x" : " "]] : [[it.box - 1, it.boxEnd, ""]];
    else if (v === null) return null;
    else edits = [[it.bulletEnd, it.bulletEnd, v ? "[x] " : "[ ] "]];
    rows[it.line][0] = put(line, edits);
    return rows;
  }
  if (field === "milestone") {
    let edits;
    if (it.mile && !value) edits = [[it.mile[0], it.mile[1], ""]];
    else if (!it.mile && value) edits = [[it.boxEnd, it.boxEnd, "◆ "]];
    else return null;
    rows[it.line][0] = put(line, edits);
    return rows;
  }
  if (field === "assignees" || field === "labels" || field === "after") {
    if (!Array.isArray(value)) return null;
    let texts;
    if (field === "after") texts = value.filter((x) => typeof x === "string" && ID.test(x)).map((x) => `<^${x}`);
    else {
      const [sign, most] = field === "assignees" ? ["@", 40] : ["#", 30];
      texts = value.map((v) => nameOf(v, most)).filter(Boolean).map((x) => sign + x);
    }
    return multi(m, rows, it, { assignees: "assignee", labels: "label", after: "after" }[field], texts);
  }
  if (field === "priority" || field === "progress" || field === "id" || field === "link") {
    let texts;
    if (value === null || value === undefined) texts = [];
    else if (field === "priority") { if (!own(PRIORITY_WORD, value)) return null; texts = [`!${PRIORITY_WORD[value]}`]; } else if (field === "progress") {
      if (!Number.isInteger(value) || value < 0 || value > 100) return null;
      texts = [`${value}%`];
    } else if (field === "id") { if (typeof value !== "string" || !ID.test(value)) return null; texts = [`^${value}`]; } else {
      const link = linkOf(value);
      if (link === null) texts = [];
      else {
        if (it.linkAt && it.linkAt[0] === "sub") {
          const [, n, a, b] = it.linkAt;
          rows[n][0] = rows[n][0].slice(0, a) + link + rows[n][0].slice(b);
          return rows;
        }
        texts = [`[[${link}]]`];
      }
    }
    if (field === "link" && it.linkAt && it.linkAt[0] === "sub") { rows.splice(it.linkAt[1], 1); return rows; }
    return multi(m, rows, it, field, texts);
  }
  return null;
}

function rowOf(it, op) { const k = op.row, list = checksOf(it); if (!Number.isInteger(k) || k < 0 || k >= list.length) throw BAD; return list[k]; }

function opCheck(m, rows, op) {
  const it = itemOf(m, op), s = rowOf(it, op);
  const now = typeof op.value === "boolean" ? op.value : !s.done, text = rows[s.line][0];
  rows[s.line][0] = text.slice(0, s.box) + (now ? "x" : " ") + text.slice(s.box + 1);
  return rows;
}
function opCheckAdd(m, rows, op) {
  const it = itemOf(m, op), text = oneLine(op.text);
  if (!text) return null;
  rows.splice(it.last + 1, 0, [`${" ".repeat(it.indent + 2)}- [${op.done ? "x" : " "}] ${text}`, rows[it.last][1] || nlOf(m)]);
  return rows;
}
function opCheckDel(m, rows, op) { rows.splice(rowOf(itemOf(m, op), op).line, 1); return rows; }
function opCheckText(m, rows, op) {
  const s = rowOf(itemOf(m, op), op), text = rows[s.line][0], next = oneLine(op.text);
  const padding = s.a === s.b && s.a === text.length && !text.endsWith(" ") && next ? " " : "";
  rows[s.line][0] = text.slice(0, s.a) + padding + next + text.slice(s.b);
  return rows;
}
function opNote(m, rows, op) {
  const it = itemOf(m, op), text = oneLine(op.text), first = it.subs.find((s) => s.kind === "note");
  if (!first) {
    if (!text) return null;
    rows.splice(it.last + 1, 0, [`${" ".repeat(it.indent + 2)}메모: ${text}`, rows[it.last][1] || nlOf(m)]);
  } else if (!text) rows.splice(first.line, 1);
  else { const line = rows[first.line][0]; rows[first.line][0] = line.slice(0, first.a) + text + line.slice(first.b); }
  return rows;
}
function opAdd(m, rows, op) {
  const section = op.section ?? -1, fields = op.fields && typeof op.fields === "object" && !Array.isArray(op.fields) ? op.fields : {};
  const where = dest(m, section, null), made = itemLines(fields).map((text) => [text, nlOf(m)]);
  if (rows.length === 1 && rows[0][0] === "" && rows[0][1] === "") return made;
  if (where >= rows.length) rows[rows.length - 1][1] = rows[rows.length - 1][1] || nlOf(m);
  rows.splice(where, 0, ...made);
  return rows;
}
function opRemove(m, rows, op) { const it = itemOf(m, op); rows.splice(it.line, it.last + 1 - it.line); return rows; }
const endOf = (rows) => rows.length - (rows.length > 1 && rows[rows.length - 1][0] === "" ? 1 : 0);
function opSectionAdd(m, rows, op) {
  const name = oneLine(op.name);
  if (!name) return null;
  if (rows.length === 1 && rows[0][0] === "" && rows[0][1] === "") return [[`## ${name}`, ""]];
  const end = endOf(rows);
  if (end >= rows.length) rows[rows.length - 1][1] = rows[rows.length - 1][1] || nlOf(m);
  rows.splice(end, 0, [`## ${name}`, nlOf(m)]);
  return rows;
}
function sectionOf(m, op) { const k = op.section; if (!Number.isInteger(k) || k < 0 || k >= m.sections.length) throw BAD; return m.sections[k]; }
function opSectionRename(m, rows, op) {
  const sec = sectionOf(m, op), name = oneLine(op.name);
  if (!name) return null;
  const line = rows[sec.line][0];
  rows[sec.line][0] = line.slice(0, sec.a) + name + line.slice(sec.b);
  return rows;
}
function opSectionRemove(m, rows, op) {
  const sec = sectionOf(m, op);
  if (m.items.some((it) => it.section === op.section)) return null;
  rows.splice(sec.line, 1);
  return rows;
}
function opSectionMove(m, rows, op) {
  sectionOf(m, op);
  const k = op.section, n = m.sections.length;
  if (!Number.isInteger(op.to)) throw BAD;
  const to = Math.max(0, Math.min(n - 1, op.to)), end = endOf(rows);
  const cuts = [...m.sections.map((s) => s.line), end];
  const ranges = m.sections.map((_, i) => rows.slice(cuts[i], cuts[i + 1]));
  const order = m.sections.map((_, i) => i);
  order.splice(order.indexOf(k), 1);
  order.splice(to, 0, k);
  let next = rows.slice(0, cuts[0]);
  for (const i of order) next = next.concat(ranges[i]);
  return next.concat(rows.slice(end));
}
function opMeta(m, rows, op) {
  const { key } = op;
  let { value } = op;
  if (own(KEY_WORD, key) === undefined) return null;
  if (value !== null && value !== undefined) {
    if (key === "view") value = VIEW_WORD[own(VIEWS, alow(String(value)))];
    else if (key === "zoom") value = ZOOM_WORD[own(ZOOMS, alow(String(value)))];
    else value = oneLine(value);
    if (!value) return null;
  } else value = null;
  const have = m.metas.find((x) => x.key === key);
  if (have) {
    if (value === null) rows.splice(have.line, 1);
    else { const line = rows[have.line][0]; rows[have.line][0] = line.slice(0, have.a) + value + line.slice(have.b); }
    return rows;
  }
  if (value === null) return null;
  const rank = KEY_ORDER.indexOf(key), later = m.metas.find((x) => KEY_ORDER.indexOf(x.key) > rank);
  const where = later ? later.line : Math.max(-1, ...m.metas.map((x) => x.line)) + 1;
  const made = [`${KEY_WORD[key]}: ${value}`, nlOf(m)];
  if (rows.length === 1 && rows[0][0] === "" && rows[0][1] === "") return [[made[0], ""]];
  if (where >= rows.length) rows[rows.length - 1][1] = rows[rows.length - 1][1] || nlOf(m);
  rows.splice(where, 0, made);
  return rows;
}
const OPS = { move: opMove, dates: opDates, set: opSet, check: opCheck, checkAdd: opCheckAdd, checkDel: opCheckDel, checkText: opCheckText, note: opNote, add: opAdd,
  remove: opRemove, sectionAdd: opSectionAdd, sectionRename: opSectionRename, sectionMove: opSectionMove, sectionRemove: opSectionRemove, meta: opMeta };

// The new body after a list of ops (each made on the text the one before left), or null when nothing changes. For a
// foreign body the first change normalises it (edit), so the ops after it are made on the canonical text: an op's item
// numbers are those of `model.items` and are turned into the canonical order here.
export function applyAll(model, ops) {
  let body = model.body, current = model, order = null;
  if (overLimit(model)) return null;
  let first = true;
  for (let op of ops) {
    if (order && typeof op.item === "number") op = { ...op, item: order.indexOf(op.item) };
    if (order && typeof op.before === "number" && op.before >= 0) op = { ...op, before: order.indexOf(op.before) };
    // the first change of a foreign body normalises it (edit maps the numbers of that one op itself)
    if (first && model.form !== "native" && !(model.form === "tasks" && op.kind === "set" && op.field === "checked" && typeof op.value === "boolean")) order = canonicalOrder(model);
    first = false;
    const d = edit(current, op);
    if (d === null) continue;
    body = body.slice(0, d.at) + d.ins + body.slice(d.at + d.del.length);
    current = parse(body, model.lang);
  }
  return body === model.body ? null : body;
}

// ---- the lenient reader (what a reader draws) and the AI's repair ---------------------------------------------------

const KO_DATE = /^([0-9]{4})년$/;
const KO_MONTH = /^([0-9]{1,2})월$/;
const KO_DAY = /^([0-9]{1,2})일$/;
const LOOSE = /^([0-9]{4})[./-]([0-9]{1,2})[./-]([0-9]{1,2})$/;
const RANGE_MARK = ["-", "→", "~", "–", "—", "->", "=>"];
const PAREN_OWNER = /\((?:담당자|담당)[ \t]*[:：][ \t]*([^()\s]{1,40})\)/g;
const META_WIDE = /^([^ \t:：]{1,20})[ \t]*：/;

const iso = (y, m, d) => { const t = `${pad(y, 4)}-${pad(m)}-${pad(d)}`; return validDate(t) ? t : null; };
const looseWord = (word) => { const f = LOOSE.exec(word); return f ? iso(Number(f[1]), Number(f[2]), Number(f[3])) : null; };

function trailing(line, start) {
  const ws = words(line, start), edits = [];
  let k = ws.length;
  while (k > 0) {
    const [a, b] = ws[k - 1], w = line.slice(a, b);
    if (k >= 3 && KO_DAY.test(w)) {
      const year = line.slice(ws[k - 3][0], ws[k - 3][1]), month = line.slice(ws[k - 2][0], ws[k - 2][1]);
      if (KO_DATE.test(year) && KO_MONTH.test(month)) {
        const got = iso(Number(year.slice(0, -1)), Number(month.slice(0, -1)), Number(w.slice(0, -1)));
        if (got) { edits.push([ws[k - 3][0], b, got]); k -= 3; continue; }
      }
    }
    const got = looseWord(w);
    if (got) edits.push([a, b, got]);
    else if (!(tokenLike(w) || RANGE_MARK.includes(w))) break;
    k--;
  }
  for (const [a, b, next] of edits) line = line.slice(0, a) + next + line.slice(b);
  return line;
}

function joinRange(line, start) {
  const ws = words(line, start), edits = [];
  let k = ws.length;
  while (k > 0) {
    const [a, b] = ws[k - 1], w = line.slice(a, b);
    if (k >= 3 && validDate(w) && RANGE_MARK.includes(line.slice(ws[k - 2][0], ws[k - 2][1])) && validDate(line.slice(ws[k - 3][0], ws[k - 3][1]))) {
      edits.push([ws[k - 3][0], b, `${line.slice(ws[k - 3][0], ws[k - 3][1])}~${w}`]);
      k -= 3;
    } else if (tokenLike(w)) k--;
    else break;
  }
  for (const [a, b, next] of edits) line = line.slice(0, a) + next + line.slice(b);
  return line;
}

function lenientItem(line) {
  const [width, i] = lead(line), found = ITEM.exec(line.slice(i));
  if (width > 3 || !found) return line;
  line = line.replace(PAREN_OWNER, (_, name) => `@${name}`);
  const start = i + found[0].length;
  return joinRange(trailing(line, start), start);
}

const pick = (card, keys) => { for (const k of keys) if (k in card && card[k] !== null) return card[k]; return null; };
function looseDate(value) {
  if (typeof value !== "string") return null;
  const text = trim(value);
  if (validDate(text)) return text;
  let f = LOOSE.exec(text);
  if (f) return iso(Number(f[1]), Number(f[2]), Number(f[3]));
  f = /^([0-9]{4})년[ \t]*([0-9]{1,2})월[ \t]*([0-9]{1,2})일$/.exec(text);
  return f ? iso(Number(f[1]), Number(f[2]), Number(f[3])) : null;
}

function fromJson(text) {
  const stripped = trim(text);
  if (!stripped || (stripped[0] !== "{" && stripped[0] !== "[")) return null;
  let data;
  try { data = JSON.parse(stripped); } catch (error) { return null; }
  let title = null;
  const columns = [];
  const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
  if (isObj(data)) {
    title = data.title || data["제목"] || data.name;
    const got = ["columns", "sections", "lanes", "열", "묶음"].map((k) => data[k]).find(Array.isArray);
    if (got) {
      for (const col of got) {
        if (!isObj(col)) continue;
        const name = ["name", "title", "이름", "열", "status"].map((k) => col[k]).find((v) => typeof v === "string") ?? "";
        const cards = ["cards", "items", "tasks", "카드", "항목"].map((k) => col[k]).find(Array.isArray) ?? [];
        columns.push([name, cards]);
      }
    } else {
      const cards = ["items", "cards", "tasks", "항목", "카드"].map((k) => data[k]).find(Array.isArray);
      if (cards === undefined) return null;
      columns.push([null, cards]);
    }
  } else if (Array.isArray(data)) columns.push([null, data]);
  else return null;
  const m = parse("", "kanban");
  if (typeof title === "string" && oneLine(title)) m.meta.title = oneLine(title);
  const names = [];
  for (const [name, cards] of columns) {
    for (let card of cards) {
      if (typeof card === "string") card = { title: card };
      if (!isObj(card)) continue;
      const it = newItem(0, -1);
      it.shown = oneLine(pick(card, ["title", "name", "제목", "task", "summary", "text", "이름", "작업"]) || "");
      let sec = name || pick(card, ["status", "column", "상태", "열", "section", "group", "묶음"]);
      if (typeof sec === "string" && oneLine(sec)) { sec = oneLine(sec); if (!names.includes(sec)) names.push(sec); it.section = names.indexOf(sec); }
      it.start = looseDate(pick(card, ["start", `fr${"om"}`, "시작", "시작일", "startDate", "start_date"]));
      it.end = looseDate(pick(card, ["end", "due", "to", "마감", "마감일", "종료", "기한", "endDate", "end_date", "deadline", "due_date"]));
      if (it.end === null && it.start !== null) { it.end = it.start; it.start = null; }
      for (const [key, keys] of [["assignees", ["assignee", "assignees", "owner", "담당", "담당자"]], ["labels", ["labels", "label", "tags", "tag", "라벨", "태그"]]]) {
        let got = pick(card, keys);
        got = typeof got === "string" ? [got] : Array.isArray(got) ? got : [];
        it[key] = got.filter((v) => typeof v === "string" || Number.isInteger(v)).map((v) => nameOf(v, key === "assignees" ? 40 : 30)).filter(Boolean);
      }
      const pri = pick(card, ["priority", "우선순위"]);
      it.priority = pri !== null ? own(PRIORITIES, alow(String(pri))) ?? null : null;
      let prog = pick(card, ["progress", "진행", "진행률", "percent"]);
      if (typeof prog === "string" && /^[0-9]{1,3}%?$/.test(prog)) prog = Number(prog.replace(/%$/, ""));
      it.progress = Number.isInteger(prog) && prog >= 0 && prog <= 100 ? prog : null;
      for (const key of ["note", "notes", "메모", "description", "설명"]) {
        if (typeof card[key] === "string" && oneLine(card[key])) { it.subs.push({ kind: "note", line: 0, text: oneLine(card[key]), done: false, box: -1, a: 0, b: 0 }); break; }
      }
      if (typeof card.checked === "boolean") it.checked = card.checked;
      m.items.push(it);
    }
  }
  m.sections = names.map((name) => ({ name, line: -1, a: 0, b: 0, done: false }));
  return [canonical(m), true];
}

// [the body with the lenient rules applied, whether any fired]. A JSON body becomes canonical text.
export function lenient(body) {
  body = typeof body === "string" ? body : "";
  const got = fromJson(body);
  if (got !== null) return got;
  const rows = split(body);
  let fired = false, firstItem = false;
  for (const row of rows) {
    const s = row[0];
    if (cpLen(s) > MAX_LINE) continue;
    const [width, i] = lead(s), rest = s.slice(i);
    if (!firstItem && width <= 3 && (SECTION.test(rest) || ITEM.test(rest))) firstItem = true;
    const found = META_WIDE.exec(rest);
    if (!firstItem && found && own(KEYS, alow(found[1])) !== undefined) row[0] = `${s.slice(0, i)}${found[1]}:${rest.slice(found[0].length)}`;
    else if (ITEM.test(rest)) row[0] = lenientItem(s);
    fired = fired || row[0] !== s;
  }
  return fired ? [join(rows), true] : [body, false];
}
// What a reader (chat, share file, 모아보기) draws: parse after the lenient rules. Never used to write minimal diffs.
export const read = (body, lang = "kanban") => parse(lenient(typeof body === "string" ? body : "")[0], lang);

// ---- the timeline's geometry (the same numbers as schedule.py; the static SVG and the live view agree) -----------------

export const DAY_WIDTH = { day: 32, week: 12, month: 4, quarter: 1.5 };
export const UNITS = ["day", "week", "month", "quarter"];
export const MAX_SPAN = 1100;
const NEAR_TODAY = 60;
const r1 = (value) => Math.floor(value * 10 + 0.5) / 10;

// [first day, last day] of the unit that holds day number `n`: a day, an ISO week (Monday first), a month, a quarter.
export function unitBounds(unit, n) {
  if (unit === "day") return [n, n];
  if (unit === "week") { const first = n - weekday(n); return [first, first + 6]; }
  const [y, mo] = toCivil(n), step = unit === "month" ? 1 : 3;
  const month = Math.floor((mo - 1) / step) * step + 1;
  const first = fromCivil(y, month, 1), total = y * 12 + (month - 1) + step;
  return [first, fromCivil(Math.floor(total / 12), (total % 12) + 1, 1) - 1];
}
export const unitFloor = (n, unit) => unitBounds(unit, n)[0];
export const unitNext = (n, unit) => unitBounds(unit, n)[1] + 1;

// [first, last] day numbers of the drawing, or null when nothing is dated.
export function axisRange(m, unit, today) {
  const spans = m.items.map(span).filter(Boolean);
  if (!spans.length) return null;
  let first = unitBounds(unit, unitBounds(unit, Math.min(...spans.map((s) => s[0])))[0] - 1)[0];
  let last = unitBounds(unit, unitBounds(unit, Math.max(...spans.map((s) => s[1])))[1] + 1)[1];
  const t = today ? dayNumber(today) : null;
  if (t !== null && first - NEAR_TODAY <= t && t <= last + NEAR_TODAY) {
    first = Math.min(first, unitBounds(unit, t)[0]);
    last = Math.max(last, unitBounds(unit, t)[1]);
  }
  return [first, last];
}

// The rows of the timeline: {section: k} and {item: n}; the unnamed section has no head row.
export function layoutRows(m) {
  const out = [];
  for (let k = -1; k < m.sections.length; k++) {
    if (k >= 0) out.push({ section: k });
    m.items.forEach((it, n) => { if (it.section === k) out.push({ item: n }); });
  }
  return out;
}

// geometry(model, unit, today) -> {unit, dayWidth, from (first day), last, to (the day after), width, todayX, bars: [{item, x, w, row}], rows, reason}.
// `reason`: "none" (no dated item) or "long" (over 1,100 days): the timeline is not drawable.
export function geometry(m, unit, today = null) {
  const px = own(DAY_WIDTH, unit);
  const got = px === undefined ? null : axisRange(m, unit, today);
  if (got === null) return { unit, dayWidth: px, from: null, to: null, width: 0, todayX: null, bars: [], rows: [], reason: "none" };
  const [first, last] = got;
  if (last - first + 1 > MAX_SPAN) return { unit, dayWidth: px, from: first, to: last, width: 0, todayX: null, bars: [], rows: [], reason: "long" };
  const bars = [], rows = layoutRows(m);
  rows.forEach((r, row) => {
    r.row = row;
    const now = r.item !== undefined ? span(m.items[r.item]) : null;
    if (now) bars.push({ item: r.item, x: r1((now[0] - first) * px), w: r1((now[1] - now[0] + 1) * px), row });
  });
  const t = today ? dayNumber(today) : null;
  return { unit, dayWidth: px, from: first, last, to: last + 1, width: r1((last - first + 1) * px),
    todayX: t !== null && first <= t && t <= last ? r1((t - first) * px + px / 2) : null, bars, rows, reason: null };
}

// For the MDX reader (mdx.js): its <Kanban> and <Timeline> are lowered to the fences this grammar reads.
export { escape as escapeTitle, oneLine };
