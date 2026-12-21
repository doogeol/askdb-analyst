// The mind map's model (design mindmap §2, §3, §7.1, §8.1). Pure: no DOM, no clock; the page and the tests use it as it is.
//
// A tree is the JSON of §2: {version, title, from, layout, removed, root: {id, label, summary, sources, edited, added,
// folded, children}}. `parseOutline` reads the fence text of §3 the way askdb/mindmap.py `parse` does (the same
// rules, mirror test), `cleanTree` is the repair of §5.2 that both need, `visible` is the §7.1 input of the layout,
// and the edit functions of §8.1 return a new tree and never change the one they are given.

export const MAX_NODES = 500, MAX_DEPTH = 6, MAX_CHILDREN = 60, MAX_LABEL = 80, MAX_SUMMARY = 300, MAX_SOURCES = 8;
export const MAX_SOURCE = 200_000, SHOW_CHILDREN = 12, FOLD_OVER = 60, MAX_REMOVED = 200, MAX_HISTORY = 100;
export const TONES = ["blue", "green", "orange", "purple", "teal", "red"];

const cps = (text) => Array.from(String(text));

// --- ids (the same as mindmap.node_id: base32(sha1("{parent}/{key}"))[:6]) --------------------------------------

function utf8(text) {
  const out = [];
  for (const ch of String(text)) {
    const c = ch.codePointAt(0);
    if (c < 0x80) out.push(c);
    else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
    else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
  }
  return out;
}

export function sha1(text) {
  const bytes = utf8(text), bits = bytes.length * 8;
  bytes.push(0x80);
  while (bytes.length % 64 !== 56) bytes.push(0);
  const high = Math.floor(bits / 0x100000000), low = bits >>> 0;
  for (const word of [high, low]) bytes.push((word >>> 24) & 255, (word >>> 16) & 255, (word >>> 8) & 255, word & 255);
  let h0 = 0x67452301, h1 = 0xefcdab89, h2 = 0x98badcfe, h3 = 0x10325476, h4 = 0xc3d2e1f0;
  const rol = (v, n) => ((v << n) | (v >>> (32 - n))) >>> 0;
  const w = new Array(80);
  for (let at = 0; at < bytes.length; at += 64) {
    for (let i = 0; i < 16; i += 1) w[i] = ((bytes[at + 4 * i] << 24) | (bytes[at + 4 * i + 1] << 16) | (bytes[at + 4 * i + 2] << 8) | bytes[at + 4 * i + 3]) >>> 0;
    for (let i = 16; i < 80; i += 1) w[i] = rol(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    let a = h0, b = h1, c = h2, d = h3, e = h4;
    for (let i = 0; i < 80; i += 1) {
      let f, k;
      if (i < 20) { f = (b & c) | (~b & d); k = 0x5a827999; }
      else if (i < 40) { f = b ^ c ^ d; k = 0x6ed9eba1; }
      else if (i < 60) { f = (b & c) | (b & d) | (c & d); k = 0x8f1bbcdc; }
      else { f = b ^ c ^ d; k = 0xca62c1d6; }
      const t = (rol(a, 5) + (f >>> 0) + e + k + w[i]) >>> 0;
      e = d; d = c; c = rol(b, 30); b = a; a = t;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0; h4 = (h4 + e) >>> 0;
  }
  return [h0, h1, h2, h3, h4];
}

const B32 = "abcdefghijklmnopqrstuvwxyz234567";
const RETRY = "23456789abcdefghijklmnopqrstuvwxyz";

// NFKC, case folded, everything but letters and digits removed.
export const key = (label) => String(label).normalize("NFKC").replace(/ß/g, "ss").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");

export function nodeId(parent, label, taken) {
  const [first] = sha1(`${parent}/${key(label)}`);
  let id = "";
  for (const shift of [27, 22, 17, 12, 7, 2]) id += B32[(first >>> shift) & 31];
  if (!taken.has(id)) return id;
  for (let n = 0; n < RETRY.length ** 2; n += 1) {
    const tail = n < RETRY.length ? RETRY[n % RETRY.length] : RETRY[Math.floor(n / RETRY.length) % RETRY.length] + RETRY[n % RETRY.length];
    const made = id.slice(0, 6 - tail.length) + tail;
    if (!taken.has(made)) return made;
  }
  return id.slice(0, 2) + taken.size;
}

export const validId = (id) => typeof id === "string" && /^[a-z0-9]{1,8}$/.test(id);

// --- walking ----------------------------------------------------------------------------------------------------

// Pre-order: [node, parent, depth].
export function* walk(tree) {
  const stack = [[tree.root, null, 0]];
  while (stack.length) {
    const [node, parent, depth] = stack.pop();
    yield [node, parent, depth];
    for (let i = node.children.length - 1; i >= 0; i -= 1) stack.push([node.children[i], node, depth + 1]);
  }
}

export function count(tree) {
  let n = 0;
  for (const _ of walk(tree)) n += 1;
  return n;
}

export const index = (tree) => new Map([...walk(tree)].map(([node, parent, depth]) => [node.id, { node, parent, depth }]));

// The nodes from the root down to `id` ([] when it is not there).
export function pathTo(tree, id) {
  const at = index(tree), out = [];
  for (let found = at.get(id); found; found = found.parent && at.get(found.parent.id)) out.unshift(found.node);
  return out;
}

export function subtreeSize(node) {
  let n = 1;
  for (const child of node.children) n += subtreeSize(child);
  return n;
}

const copyNode = (node) => ({ ...node, sources: node.sources.map((s) => ({ ...s })), children: node.children.map(copyNode) });
export const copyTree = (tree) => ({ ...tree, from: tree.from ? { ...tree.from } : null, removed: [...tree.removed], root: copyNode(tree.root) });

// --- repair (§5.2, the part a tree read from a fence needs; the same steps as mindmap.clean) -------------------

const CTRL = /[\x00-\x1f\x7f-\x9f\u2028\u2029]/g;
const LEAD = /^(?:#{1,6}|[-*+•]|\d{1,3}[.)])\s+/;
const SCHEME = /^[A-Za-z][A-Za-z0-9+.-]*:/;
const WRAPS = ["**", "__", "`"];
const squash = (text) => String(text).replace(CTRL, " ").split(/\s+/).filter(Boolean).join(" ");

// One line of text: control characters to blanks, list and heading marks and wrapping emphasis taken off, blanks
// collapsed, masked, cut to `most` characters (the last one `…`).
export function tidy(value, mask, most) {
  if (typeof value === "boolean" || !["string", "number"].includes(typeof value)) return "";
  let text = squash(value);
  for (let i = 0; i < 4; i += 1) {
    const before = text;
    text = text.replace(LEAD, "");
    for (const mark of WRAPS) if (text.length > 2 * mark.length && text.startsWith(mark) && text.endsWith(mark)) text = text.slice(mark.length, -mark.length).trim();
    if (text === before) break;
  }
  if (mask && text) text = squash(mask(text));
  const chars = cps(text);
  return chars.length <= most ? text : `${chars.slice(0, most - 1).join("")}…`;
}

const validPath = (path, extra = "") => typeof path === "string" && path.length >= 1 && path.length <= 500 && !path.includes("..") && !path.startsWith("/")
  && !/[\x00-\x1f\x7f-\x9f\\#]/.test(path) && !(extra && [...extra].some((c) => path.includes(c))) && !SCHEME.test(path);
const CID = /^c[0-9a-f]{10}$/, EID = /^[\w.-]{1,64}$/, LINES = /^\d+(?:-\d+)?$/;

export function cleanSource(src) {
  if (!src || typeof src !== "object") return null;
  if (src.kind === "page") {
    if (!validPath(src.path)) return null;
    const heading = typeof src.heading === "string" ? squash(src.heading).slice(0, 200) : "";
    return { kind: "page", path: src.path, ...(heading ? { heading } : {}) };
  }
  if (src.kind === "chat") {
    if (typeof src.cid !== "string" || !CID.test(src.cid)) return null;
    return { kind: "chat", cid: src.cid, ...(typeof src.eid === "string" && EID.test(src.eid) ? { eid: src.eid } : {}) };
  }
  if (src.kind === "doc") {
    const { source, path, lines } = src;
    if (!(typeof source === "string" && source.length >= 1 && source.length <= 200 && !/[\x00-\x1f\x7f-\x9f/\\:]/.test(source) && validPath(path, ":"))) return null;
    return { kind: "doc", source, path, ...(typeof lines === "string" && LINES.test(lines) ? { lines } : {}) };
  }
  return null;
}

const sameSource = (a, b) => JSON.stringify([a.kind, a.path, a.heading, a.cid, a.eid, a.source, a.lines]) === JSON.stringify([b.kind, b.path, b.heading, b.cid, b.eid, b.source, b.lines]);

export function cleanSources(list) {
  const out = [];
  for (const raw of Array.isArray(list) ? list : []) {
    const found = cleanSource(raw);
    if (found && !out.some((x) => sameSource(x, found))) out.push(found);
  }
  return out.slice(0, MAX_SOURCES);
}

export function cleanFrom(given) {
  if (!given || typeof given !== "object") return null;
  const { type } = given;
  if (type === "notes") {
    if (!Array.isArray(given.paths)) return null;
    const paths = [...new Set(given.paths.filter((p) => validPath(p, "|")))].slice(0, 200);
    return paths.length ? { type, paths } : null;
  }
  if (type === "folder") return validPath(given.path, "|") ? { type, path: given.path } : null;
  if (type === "wiki") return { type };
  if (type === "chat") return typeof given.cid === "string" && CID.test(given.cid) ? { type, cid: given.cid } : null;
  if (type === "answer") return typeof given.cid === "string" && CID.test(given.cid) && typeof given.eid === "string" && EID.test(given.eid) ? { type, cid: given.cid, eid: given.eid } : null;
  return null;
}

// "ident": the key of a label, or the folded label itself when it has no letter or digit ("→" and "…" stay two branches)
const ident = (label) => key(label) || String(label).toLowerCase();

const make = (label) => ({ id: "", label, summary: "", sources: [], edited: false, added: false, folded: false, children: [] });

// The nodes a raw outline node stands for (a node without a label is dropped and its children take its place).
function read(raw, depth, mask) {
  if (!raw || typeof raw !== "object" || depth > 40) return [];
  const kids = depth + 1 <= 40 ? (raw.children || []).flatMap((c) => read(c, depth + 1, mask)) : [];
  const label = tidy(raw.label, mask, MAX_LABEL);
  if (!label) return kids;
  const node = make(label);
  node.summary = tidy(raw.summary, mask, MAX_SUMMARY);
  if (node.summary && key(node.summary) === key(label)) node.summary = "";
  node.sources = cleanSources(raw.sources);
  node.edited = raw.edited === true;
  node.added = raw.added === true;
  node.folded = raw.folded === true;
  node.id = typeof raw.id === "string" && validId(raw.id) ? raw.id : "";
  node.children = kids;
  return [node];
}

function mergeSame(children, notes) {
  const out = [], seen = new Map();
  for (const child of children) {
    const first = seen.get(ident(child.label));
    if (!first) { seen.set(ident(child.label), child); out.push(child); continue; }
    first.children.push(...child.children);
    first.sources = [...first.sources, ...child.sources.filter((x) => !first.sources.some((y) => sameSource(x, y)))].slice(0, MAX_SOURCES);
    first.summary = first.summary || child.summary;
    first.edited = first.edited || child.edited;
    first.added = first.added || child.added;
    notes.deduped += 1;
  }
  return out;
}

function shape(node, depth, notes) {
  node.children = mergeSame(node.children, notes);
  while (node.children.length === 1 && ident(node.children[0].label) === ident(node.label)) node.children = mergeSame(node.children[0].children, notes);
  if (depth >= MAX_DEPTH) {
    for (const child of node.children) notes.deep += subtreeSize(child);
    node.children = [];
  }
  if (node.children.length > MAX_CHILDREN) {
    notes.wide += node.children.length - MAX_CHILDREN;
    node.children = node.children.slice(0, MAX_CHILDREN);
  }
  for (const child of node.children) shape(child, depth + 1, notes);
}

// ids: in pre-order a valid given one that no earlier node has stays; the rest come from the label
function finish(root) {
  const order = [];
  const stack = [[root, null]];
  while (stack.length) {
    const [node, parent] = stack.pop();
    order.push([node, parent]);
    for (let i = node.children.length - 1; i >= 0; i -= 1) stack.push([node.children[i], node]);
  }
  const reserved = new Set();
  for (const [node] of order) if (node !== root && node.id && node.id !== "r" && !reserved.has(node.id)) reserved.add(node.id);
  const taken = new Set(["r"]), used = new Set();
  root.id = "r";
  for (const [node, parent] of order) {
    if (node === root) continue;
    if (node.id && !used.has(node.id) && node.id !== "r") { /* kept */ }
    else node.id = nodeId(parent.id, node.label, new Set([...taken, ...reserved]));
    used.add(node.id);
    taken.add(node.id);
  }
}

// Any {title?, from?, layout?, removed?, root: {label, summary, sources, id, edited, added, folded, children}} ->
// [tree, notices]; null when nothing is left.
export function cleanTree(given, { mask = null } = {}) {
  const notes = { deduped: 0, deep: 0, wide: 0, many: 0 };
  const title = tidy(given.title, mask, 120);
  const nodes = read(given.root, 0, mask);
  if (!nodes.length) return null;
  const root = nodes.length === 1 ? nodes[0] : Object.assign(make(title || "마인드맵"), { children: nodes });
  shape(root, 0, notes);
  const total = subtreeSize(root);
  if (total > MAX_NODES) {
    const keep = new Set();
    let row = [root];
    while (row.length && keep.size < MAX_NODES) {
      const next = [];
      for (const node of row) {
        if (keep.size >= MAX_NODES) break;
        keep.add(node);
        next.push(...node.children);
      }
      row = next;
    }
    const todo = [root];
    while (todo.length) { const node = todo.pop(); node.children = node.children.filter((c) => keep.has(c)); todo.push(...node.children); }
    notes.many = total - keep.size;
  }
  finish(root);
  const removed = [...new Set((Array.isArray(given.removed) ? given.removed : []).filter(validId))].slice(-MAX_REMOVED);
  const notices = [];
  if (notes.deduped) notices.push({ code: "deduped", text: `이름이 같은 가지 ${notes.deduped}개를 하나로 합쳤습니다.` });
  if (notes.deep) notices.push({ code: "too_deep", text: `${MAX_DEPTH}단계보다 깊은 가지 ${notes.deep}개를 뺐습니다.` });
  if (notes.wide) notices.push({ code: "too_wide", text: `한 가지 아래 ${MAX_CHILDREN}개를 넘는 ${notes.wide}개를 뺐습니다.` });
  if (notes.many) notices.push({ code: "too_many", text: `마인드맵은 ${MAX_NODES}개까지입니다. 얕은 가지부터 남기고 ${notes.many}개를 뺐습니다.` });
  return [{ version: 1, title: title || root.label, from: cleanFrom(given.from), layout: ["auto", "right", "both"].includes(given.layout) ? given.layout : "auto", removed, root }, notices];
}

// --- reading the fence (§3.2) -----------------------------------------------------------------------------------

const NODE = /^( *)(?:[-*+•]|\d{1,3}[.)]) +(.*?)(?: \^([a-z0-9]{1,8})([!+~]{0,3}))?\s*$/;
const HEAD = /^( *)(#{1,6})[ \t]+(.*?)(?: \^([a-z0-9]{1,8})([!+~]{0,3}))?\s*$/;
const HEADER = /^(제목|title|만든\s*곳|from|배치|layout|뺀\s*것|removed)\s*[:：]\s*(.*?)\s*$/i;
const HEADER_NAMES = { 제목: "title", title: "title", 만든곳: "origin", from: "origin", 배치: "layout", layout: "layout", 뺀것: "removed", removed: "removed" };
const LAYOUT_WORDS = { 자동: "auto", 오른쪽: "right", 양쪽: "both", auto: "auto", right: "right", both: "both" };

function origin(text) {
  const t = text.trim();
  if (t === "위키") return { type: "wiki" };
  const at = t.indexOf(" ");
  const kind = at < 0 ? t : t.slice(0, at), rest = (at < 0 ? "" : t.slice(at + 1)).trim();
  if (kind === "노트") return { type: "notes", paths: rest.split(" | ").map((p) => p.trim()).filter(Boolean) };
  if (kind === "폴더") return { type: "folder", path: rest };
  if (kind === "대화") return { type: "chat", cid: rest };
  if (kind === "답") {
    const cut = rest.indexOf(" ");
    return { type: "answer", cid: cut < 0 ? rest : rest.slice(0, cut), eid: (cut < 0 ? "" : rest.slice(cut + 1)).trim() };
  }
  return null;
}

function reference(text) {
  const t = text.trim();
  let m = /^대화:\s*(c[0-9a-f]{10})(?:#(\S+))?$/.exec(t);
  if (m) return { kind: "chat", cid: m[1], ...(m[2] ? { eid: m[2] } : {}) };
  m = /^자료:\s*([^/]+)\/(.+?)(?::(\d+(?:-\d+)?))?$/.exec(t);
  if (m) return { kind: "doc", source: m[1].trim(), path: m[2].trim(), ...(m[3] ? { lines: m[3] } : {}) };
  const hash = t.indexOf("#");
  const path = (hash < 0 ? t : t.slice(0, hash)).trim(), heading = hash < 0 ? "" : t.slice(hash + 1).trim();
  return path.endsWith(".md") ? { kind: "page", path, ...(heading ? { heading } : {}) } : null;
}

// The tree of a fence's text, or null when it holds no node. Never throws.
export function parseOutline(source, { mask = null } = {}) {
  try {
    return outline(String(source ?? "").slice(0, MAX_SOURCE), mask);
  } catch {
    return null;
  }
}

function outline(text, mask) {
  const header = {}, roots = [], stack = [];
  let last = null;
  for (const raw of text.split("\n")) {
    let line = raw.replace(/\r/g, "").replace(/\s+$/, "");
    const lead = line.length - line.replace(/^[ \t]+/, "").length;
    line = line.slice(0, lead).replace(/\t/g, "  ") + line.slice(lead);
    const shown = line.replace(/^\s+/, "");
    if (!shown || shown.startsWith("%%")) continue;
    let m;
    if (last === null && (m = HEADER.exec(shown))) { header[HEADER_NAMES[m[1].replace(/\s+/g, "").toLowerCase()]] = m[2]; continue; }
    if (shown[0] === ">") { if (last) last.note.push(shown.slice(1, 2) === " " ? shown.slice(1).replace(/^ +/, "") : shown.slice(1).trim()); continue; }
    if (shown[0] === "@") { const ref = last ? reference(shown.slice(1)) : null; if (ref) last.sources.push(ref); continue; }
    let indent, label, given, marks;
    if ((m = HEAD.exec(line))) { indent = 2 * (m[2].length - 1); [, , , label, given] = m; marks = m[5] || ""; }
    else if ((m = NODE.exec(line))) { indent = m[1].length; label = m[2]; given = m[3]; marks = m[4] || ""; }
    else continue;
    last = { label, id: given || "", edited: marks.includes("!"), added: marks.includes("+"), folded: marks.includes("~"), sources: [], note: [], children: [] };
    while (stack.length && stack[stack.length - 1][0] >= indent) stack.pop();
    (stack.length ? stack[stack.length - 1][1].children : roots).push(last);
    stack.push([indent, last]);
  }
  if (!roots.length) return null;
  const plain = (n) => ({ label: n.label, id: n.id, edited: n.edited, added: n.added, folded: n.folded, sources: n.sources, summary: n.note.join(" "), children: n.children.map(plain) });
  const title = header.title || "";
  const nodes = roots.map(plain);
  const root = nodes.length === 1 ? nodes[0] : { label: title || "마인드맵", children: nodes };
  const removed = (header.removed || "").split(/\s+/).filter(validId);
  const done = cleanTree({ title, from: header.origin !== undefined ? origin(header.origin) : null, layout: LAYOUT_WORDS[(header.layout || "").trim().toLowerCase()] || "auto", removed, root }, { mask });
  return done ? done[0] : null;
}

// --- what is shown (§7.1) ---------------------------------------------------------------------------------------

// The ids whose children are shown at first.
export function defaultOpen(tree) {
  const open = new Set();
  const total = count(tree);
  const folded = [...walk(tree)].some(([node]) => node.folded);
  for (const [node, , depth] of walk(tree)) {
    if (!node.children.length) continue;
    const small = total <= FOLD_OVER && !folded;
    if (small ? true : depth <= 1 && !node.folded) open.add(node.id);
  }
  return open;
}

// The tree the layout draws: {id, label, children, more?, hidden}. `open`: ids whose children are shown; `all`: ids
// whose every child is shown (else at most SHOW_CHILDREN − 1 and a 더 보기 node).
export function visible(tree, open = defaultOpen(tree), all = new Set()) {
  const make = (node) => {
    const out = { id: node.id, label: node.label, more: false, hidden: 0, total: node.children.length, children: [] };
    if (!node.children.length) return out;
    if (!open.has(node.id)) { out.hidden = node.children.length; return out; }
    if (node.children.length > SHOW_CHILDREN && !all.has(node.id)) {
      out.children = node.children.slice(0, SHOW_CHILDREN - 1).map(make);
      const rest = node.children.length - (SHOW_CHILDREN - 1);
      out.children.push({ id: `${node.id}:more`, label: `더 보기 (${rest}개)`, more: true, hidden: 0, total: 0, children: [] });
    } else {
      out.children = node.children.map(make);
    }
    return out;
  };
  return make(tree.root);
}

// --- search -----------------------------------------------------------------------------------------------------

const fold = (s) => String(s).normalize("NFKC").toLowerCase();

// The ids (pre-order) whose label or summary holds `text`.
export function find(tree, text) {
  const needle = fold(text).trim();
  if (!needle) return [];
  const out = [];
  for (const [node] of walk(tree)) if (fold(node.label).includes(needle) || fold(node.summary).includes(needle)) out.push(node.id);
  return out;
}

// --- edits (§8.1): each returns a new tree; a refused one returns the tree it was given -------------------------

export function newId(tree) {
  const taken = new Set([...walk(tree)].map(([n]) => n.id));
  for (;;) {
    let id = "u";
    for (let i = 0; i < 5; i += 1) id += Math.floor(Math.random() * 36).toString(36);
    if (!taken.has(id)) return id;
  }
}

function change(tree, id, fn) {
  const next = copyTree(tree);
  const at = index(next).get(id);
  if (!at) return tree;
  return fn(next, at) ?? next;
}

const oneLine = (text, max) => tidy(text, null, max);

export function rename(tree, id, label) {
  const clean = oneLine(label, MAX_LABEL);
  if (!clean) return tree;
  return change(tree, id, (next, { node }) => {
    if (node.label === clean) return tree;
    node.label = clean;
    node.edited = true;
  });
}

export function describe(tree, id, summary) {
  const clean = oneLine(summary, MAX_SUMMARY);
  return change(tree, id, (next, { node }) => {
    if (node.summary === clean) return tree;
    node.summary = clean;
    node.edited = true;
  });
}

function fresh(tree, label, id) {
  return { id: id || newId(tree), label: oneLine(label, MAX_LABEL) || "새 가지", summary: "", sources: [], edited: true, added: false, folded: false, children: [] };
}

export function addChild(tree, id, label = "새 가지", given = null) {
  return change(tree, id, (next, { node, depth }) => {
    if (depth >= MAX_DEPTH || node.children.length >= MAX_CHILDREN || count(next) >= MAX_NODES) return tree;
    node.children.push(fresh(tree, label, given));
    node.folded = false;
  });
}

export function addSibling(tree, id, label = "새 가지", given = null) {
  return change(tree, id, (next, { node, parent }) => {
    if (!parent || parent.children.length >= MAX_CHILDREN || count(next) >= MAX_NODES) return tree;
    parent.children.splice(parent.children.indexOf(node) + 1, 0, fresh(tree, label, given));
  });
}

export function remove(tree, id) {
  if (id === tree.root.id) return tree;
  return change(tree, id, (next, { node, parent }) => {
    parent.children.splice(parent.children.indexOf(node), 1);
    const gone = [];
    for (const [n] of walk({ root: node })) if (!n.edited) gone.push(n.id);
    next.removed = [...next.removed.filter((r) => !gone.includes(r)), ...gone].slice(-MAX_REMOVED);
  });
}

export function move(tree, id, parentId, at = Infinity) {
  if (id === tree.root.id) return tree;
  const found = index(tree);
  const moving = found.get(id), target = found.get(parentId);
  if (!moving || !target || !moving.parent) return tree;
  if (parentId === id || pathTo(tree, parentId).some((n) => n.id === id)) return tree;   // into its own subtree
  return change(tree, id, (next, { node, parent }) => {
    const to = index(next).get(parentId).node;
    if (to.children.length >= MAX_CHILDREN && to !== parent) return tree;
    const from = parent.children.indexOf(node);
    parent.children.splice(from, 1);
    const place = Math.max(0, Math.min(to.children.length, at === Infinity ? to.children.length : at));
    to.children.splice(place, 0, node);
    node.edited = true;
    to.folded = false;
    let deepest = 0;
    const measure = (n, d) => { deepest = Math.max(deepest, d); n.children.forEach((c) => measure(c, d + 1)); };
    measure(next.root, 0);
    if (deepest > MAX_DEPTH) return tree;
  });
}

export function setFolded(tree, id, folded) {
  return change(tree, id, (next, { node }) => {
    if (node.folded === !!folded) return tree;
    node.folded = !!folded;
  });
}

export function setLayout(tree, mode) {
  if (!["auto", "right", "both"].includes(mode) || tree.layout === mode) return tree;
  return { ...tree, layout: mode };
}

// What is sent to the server: the display-only fields (title, found of a source) stay out.
export function forSave(tree) {
  const out = copyTree(tree);
  const strip = (node) => {
    node.sources = node.sources.map((s) => { const { title, found, ...rest } = s; return rest; });
    node.children.forEach(strip);
  };
  strip(out.root);
  return out;
}

// --- undo (§8.1): whole trees, at most MAX_HISTORY ---------------------------------------------------------------

export class History {
  constructor(first) { this.past = []; this.future = []; this.now = first; }

  push(next) {
    if (next === this.now) return this.now;
    this.past.push(this.now);
    if (this.past.length > MAX_HISTORY) this.past.shift();
    this.future = [];
    this.now = next;
    return next;
  }

  undo() { if (this.past.length) { this.future.push(this.now); this.now = this.past.pop(); } return this.now; }

  redo() { if (this.future.length) { this.past.push(this.now); this.now = this.future.pop(); } return this.now; }

  get canUndo() { return this.past.length > 0; }

  get canRedo() { return this.future.length > 0; }
}
