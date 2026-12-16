// Pure helpers of the dashboard's web app cards (dashapp.js): no imports, no page. They run under a bare JavaScript
// engine in the tests.

export const KINDS = ["tick", "error", "blocked"];
export const TEXT_MAX = 300;

// A message from a running app frame, accepted only from that frame's own contentWindow, from an opaque origin ("null"),
// while the frame is still the card's current one, and only in the one shape BOOT sends. `frames` is a Map of
// frame element -> {card, fid, active: () => the card's current fid}. Returns {card, kind, text} or null.
export function accept(frames, event) {
  if (!event || !event.source || !frames) return null;
  for (const [frame, held] of frames) {
    if (!frame || event.source !== frame.contentWindow) continue;
    if (event.origin !== "null") return null;
    if (!held || !held.fid || typeof held.active !== "function" || held.active() !== held.fid) return null;
    const data = event.data;
    if (!data || typeof data !== "object" || Array.isArray(data)) return null;
    const proto = Object.getPrototypeOf(data);
    if (proto !== Object.prototype && proto !== null) return null;
    if (data.askdbApp !== 1 || typeof data.kind !== "string" || !KINDS.includes(data.kind) || typeof data.text !== "string") return null;
    return { card: held.card, kind: data.kind, text: data.text.slice(0, TEXT_MAX) };
  }
  return null;
}

// Who made a version, in words.
export const BY = { chat: "대화", person: "직접", ai: "AI", copy: "복제" };
export const byWord = (by) => BY[by] || "알 수 없음";

// The scan's warnings as lines for the person (never a block; too_big is said by the caller).
export function warningLines(scan) {
  const list = scan && Array.isArray(scan.warnings) ? scan.warnings : [];
  return list.filter((w) => w && typeof w.text === "string")
    .map((w) => (typeof w.count === "number" && w.count > 1 ? `${w.text} (${w.count}곳)` : w.text));
}

// Bytes of a text as UTF-8, without TextEncoder.
export function utf8Bytes(text) {
  let n = 0;
  const s = String(text ?? "");
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c < 0x80) n += 1;
    else if (c < 0x800) n += 2;
    else if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length) { n += 4; i++; }
    else n += 3;
  }
  return n;
}

const LCS_MAX = 4000000;  // cells of the table; past that the middle is shown as all removed then all added

// A unified diff of two texts (one file, `context` lines around each change), as diff.js reads it. "" when equal.
export function unifiedDiff(before, after, { name = "app.html", context = 3 } = {}) {
  const a = String(before ?? "").split("\n"), b = String(after ?? "").split("\n");
  if (a.length && a[a.length - 1] === "") a.pop();
  if (b.length && b[b.length - 1] === "") b.pop();
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length, endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
  if (start === endA && start === endB) return "";
  const midA = a.slice(start, endA), midB = b.slice(start, endB);
  const ops = [];  // [type, text, oldNo, newNo]
  for (let i = 0; i < start; i++) ops.push([" ", a[i], i + 1, i + 1]);
  if (midA.length * midB.length <= LCS_MAX) {
    const n = midA.length, m = midB.length;
    const table = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        table[i][j] = midA[i] === midB[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
      }
    }
    let i = 0, j = 0;
    while (i < n || j < m) {
      if (i < n && j < m && midA[i] === midB[j]) { ops.push([" ", midA[i], start + i + 1, start + j + 1]); i++; j++; }
      else if (i < n && (j >= m || table[i + 1][j] >= table[i][j + 1])) { ops.push(["-", midA[i], start + i + 1, null]); i++; }
      else { ops.push(["+", midB[j], null, start + j + 1]); j++; }
    }
  } else {
    midA.forEach((line, i) => ops.push(["-", line, start + i + 1, null]));
    midB.forEach((line, j) => ops.push(["+", line, null, start + j + 1]));
  }
  for (let k = 0; k < a.length - endA; k++) ops.push([" ", a[endA + k], endA + k + 1, endB + k + 1]);
  // Hunks: runs of changes with `context` equal lines around them.
  const changed = ops.map((op) => op[0] !== " ");
  const keep = changed.map((_, i) => {
    for (let d = -context; d <= context; d++) if (changed[i + d]) return true;
    return false;
  });
  const out = [`--- a/${name}`, `+++ b/${name}`];
  let i = 0;
  while (i < ops.length) {
    if (!keep[i]) { i++; continue; }
    let j = i;
    while (j < ops.length && keep[j]) j++;
    const part = ops.slice(i, j);
    const oldStart = part.find((op) => op[2] !== null)?.[2] ?? (ops.slice(0, i).reverse().find((op) => op[2] !== null)?.[2] ?? 0);
    const newStart = part.find((op) => op[3] !== null)?.[3] ?? (ops.slice(0, i).reverse().find((op) => op[3] !== null)?.[3] ?? 0);
    const oldCount = part.filter((op) => op[0] !== "+").length, newCount = part.filter((op) => op[0] !== "-").length;
    out.push(`@@ -${oldStart},${oldCount} +${newStart},${newCount} @@`);
    for (const op of part) out.push(op[0] + op[1]);
    i = j;
  }
  return `${out.join("\n")}\n`;
}

// A random id for one running frame, from 16 random bytes.
export function frameId(bytes) {
  return Array.from(bytes || [], (b) => (b & 255).toString(16).padStart(2, "0")).join("");
}
