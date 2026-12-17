// Note citations of a note conversation (design note chat §6.1, §7.1): `[§3]` in an answer names one passage
// of one note. Pure helpers (no screen state), so that a bare JavaScript engine can run them in the tests.
import { h } from "./ui.js";

// The same pattern as note_chat.REF on the server.
export const REF = /\[§(\d{1,3})\]/g;
// The evidence numbers of cite.py (`[1]`, `[1, 2]`), taken out of text that goes into a note.
const EVIDENCE = /[ \t]?(?<![A-Za-z0-9_)])\[(\d{1,2}(?:\s*,\s*\d{1,2}){0,4})\](?!\()/g;
const CODE = /(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`)/;   // a code block or span: its text is never changed
const TITLE = 60;

// The answer without its markers (`[§2]` and the evidence numbers), outside code.
export function stripRefs(text) {
  return String(text ?? "").split(CODE).map((part, i) => (i % 2 ? part
    : part.replace(/[ \t]?\[§\d{1,3}\]/g, "").replace(EVIDENCE, ""))).join("");
}

const oneLine = (text, most) => {
  const line = String(text ?? "").replace(/\s+/g, " ").trim();
  const chars = [...line];
  return chars.length > most ? `${chars.slice(0, most - 1).join("").trimEnd()}…` : line;
};

// The text of a note with the answer put in at `at` (a place in `base`): a heading with the question, the
// answer without markers, and a line that says who wrote it. The blank lines around it are exactly one.
// `base` comes back as it was: the caller hands both to the reviewed, undoable insert of the wiki screen.
export function composeInsert(base, at, question, answer, day) {
  const place = Math.max(0, Math.min(base.length, Number.isInteger(at) ? at : base.length));
  const head = base.slice(0, place).replace(/(?:[ \t]*\n)+[ \t]*$/, "").replace(/[ \t]+$/, "");
  const tail = base.slice(place).replace(/^(?:[ \t]*\n)+/, "");
  const title = oneLine(question, TITLE) || "질문";
  const body = stripRefs(answer).replace(/^\s+|\s+$/g, "").replace(/\n{3,}/g, "\n\n");
  const block = `## ${title}\n\n${body}\n\n> 대화에서 AI가 쓴 답입니다 (${day}). 확인한 뒤 쓰세요.`;
  const text = `${head ? `${head}\n\n` : ""}${block}\n${tail ? `\n${tail}` : ""}`;
  return { base, text };
}

// The ref a number names, or null.
export const sectionAt = (refs, k) => (Array.isArray(refs) ? refs.find((ref) => ref?.k === Number(k)) || null : null);

const SKIP = "pre, code, a, button";

// Replaces each `[§k]` of the rendered answer that `entry.note.refs` knows by a button; an unknown number stays
// text. `open(ref)` is what a press does. Only text nodes are touched (splitText / replaceWith, no markup).
export function decorate(box, entry, open) {
  const refs = entry?.note?.refs;
  if (!box || !Array.isArray(refs) || !refs.length) return;
  const found = [];
  const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeValue.includes("[§") && !node.parentElement?.closest(SKIP)) found.push(node);
  }
  const counts = new Map();
  for (const node of found) {
    const text = node.nodeValue;
    const parts = [];
    let from = 0;
    for (const match of text.matchAll(REF)) {
      const ref = sectionAt(refs, match[1]);
      if (!ref) continue;
      const n = (counts.get(ref.k) || 0) + 1;
      counts.set(ref.k, n);
      if (match.index > from) parts.push(text.slice(from, match.index));
      const where = ref.heading || "앞부분";
      parts.push(h("button", { type: "button", class: "nc-ref", "data-key": `${entry.id}-nref-${ref.k}-${n}`,
        "aria-label": `노트 근거 ${ref.k}: ${ref.title || ""} › ${where}`, title: ref.quote || null,
        onclick: () => open?.(ref) }, `§${ref.k}`));
      from = match.index + match[0].length;
    }
    if (!parts.length) continue;
    if (from < text.length) parts.push(text.slice(from));
    node.replaceWith(...parts);
  }
}

// The 읽기 view numbers its blocks after `readable` + `dropTitle` (wikitext.js): `askdb:auto` lines are left out, the
// leading blank lines and a leading `# <title>` are cut. Refs and the selection use lines of the body (what the editor
// holds). `toRead[i]` is the read-view line of body line i+1 (or the next kept one); `toBody[r]` the reverse.
export function readLineMap(text, title) {
  const lines = String(text).split("\n");
  const kept = [];
  lines.forEach((line, i) => { if (!/^\s*<!--\s*askdb:auto\b.*-->\s*$/.test(line)) kept.push(i); });
  let start = 0;
  while (start < kept.length && !lines[kept[start]].trim()) start++;
  const first = start < kept.length ? /^#\s+(.*?)(?:\s+#+)?\s*$/.exec(lines[kept[start]]) : null;
  const same = (a, b) => String(a).normalize("NFC").replace(/\s+/g, " ").trim() === String(b).normalize("NFC").replace(/\s+/g, " ").trim();
  if (first && same(first[1], title)) start++;
  const toRead = new Array(lines.length).fill(0), toBody = [0];
  kept.slice(start).forEach((i, n) => { toRead[i] = n + 1; toBody[n + 1] = i + 1; });
  for (let i = lines.length - 2; i >= 0; i--) if (!toRead[i]) toRead[i] = toRead[i + 1] || 1;
  return { toRead: (line) => toRead[Math.max(0, Math.min(lines.length - 1, line - 1))] || 1,
    toBody: (line) => toBody[Math.max(1, Math.min(toBody.length - 1, line))] || line };
}
