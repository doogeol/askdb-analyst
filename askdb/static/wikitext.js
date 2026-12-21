// The saved text of a wiki page as the reader is shown it, shared by the wiki screen (wiki.js) and the window that
// shows one table (tablewin.js): what is not drawn, links to pages, and which tables there are, in order.
import { h, icon } from "./ui.js";
import * as markdown from "./markdown.js";
import { partsOf, resolvePage } from "./wikiview.js";

// A link to a page by its relative path, of any depth: `[x](../terms/y.md)`, `[x](b.md)`. Bounded: the label is at
// most 500 characters (one level of brackets inside), the address 300; longer lines are left as they are.
const PAGE_LINK = /(?<!!)\[((?:[^[\]\n]|\[[^\]\n]{0,200}\]){0,500})\]\(([^()\s<>\\]{1,300}\.mdx?)\)/g;
const MAX_LINE = 5000;
export const LINK_MARK = "askdb-wiki-link:";

// The text between the front matter's `---` lines is askdb's bookkeeping.
export function withoutFront(text) {
  const value = String(text ?? "").replace(/^﻿/, "").replace(/\r\n?/g, "\n");
  const front = /^---\n(?=[A-Za-z_]+:|\{)[\s\S]*?\n---[ \t]*(?:\n|$)/.exec(value);
  return front ? value.slice(front[0].length) : value;
}

export const readable = (text) => withoutFront(text).split("\n")
  .filter((line) => !/^\s*<!--\s*askdb:auto\b.*-->\s*$/.test(line)).join("\n")
  .replace(/^(?:[ \t\r]*\n)+|\s+$/g, "");   // blank lines, not the first paragraph's indent

// The page head already says the title: a leading h1 that repeats it is not drawn again (display only).
export function dropTitle(lines, title) {
  const at = lines.findIndex((line) => line.trim() !== "");
  const same = (a, b) => String(a).normalize("NFC").replace(/\s+/g, " ").trim() === String(b).normalize("NFC").replace(/\s+/g, " ").trim();
  const first = at < 0 ? null : /^#\s+(.*?)(?:\s+#+)?\s*$/.exec(lines[at]);
  if (first && same(first[1], title)) lines.splice(0, at + 1);
  return lines;
}

// "## 근거" and the lines up to the next `#` or `##`: drawn as rows of evidence, not as text. [start, end] or null.
export function evidenceRange(lines) {
  const start = lines.findIndex((line) => /^##\s+근거\s*$/.test(line));
  if (start < 0) return null;
  const end = lines.findIndex((line, i) => i > start && /^#{1,2}\s/.test(line));
  return [start, end < 0 ? lines.length : end];
}

export const memoAt = (lines) => lines.findIndex((line) => /^##\s+메모\s*$/.test(line));

// markdown.js makes links of web addresses only and has no hook for page paths: a link to a listed page goes through
// it as a code span, which `ctx.fileRef` turns back into a link inside the app. One that leaves wiki/ or names no
// listed page is left as it is (text).
export function marked(text, rel, pages) {
  const links = [];
  let fence = false;
  const lines = text.split("\n").map((line) => {
    if (/^ {0,3}(```|~~~)/.test(line)) fence = !fence;
    return fence || line.length > MAX_LINE || !line.includes("](") ? line : line.replace(PAGE_LINK, (all, label, target) => {
      const path = resolvePage(rel, target, pages);
      return path ? `\`${LINK_MARK}${links.push({ label, path }) - 1}\`` : all;
    });
  });
  return { source: lines.join("\n"), links };
}

// No address leaves the app from a page: any other link is its words and, if different, its address.
export function unlink(value) {
  if (Array.isArray(value)) return value.flatMap((item) => (item?.type === "link" ? words(item) : [unlink(item)]));
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value).map(([key, inner]) => [key, unlink(inner)]));
}

function words(link) {
  const inner = unlink(link.children);
  const bare = inner.length === 1 && inner[0].text === link.href;
  return bare ? inner : [...inner, { type: "text", text: ` (${link.href})` }];
}

// The tables of a page, in the order the 읽기 view draws them: [{block, links}]. "Table number n" is the n-th of these.
export function tablesOf(text, title, rel, pages) {
  const lines = dropTitle(readable(text).split("\n"), title);
  const cut = evidenceRange(lines);
  const found = [];
  const walk = (blocks, links) => {
    for (const block of blocks) {
      if (block.type === "table") found.push({ block, links });
      if (block.blocks) walk(block.blocks, links);
    }
  };
  for (const part of cut ? [lines.slice(0, cut[0]), lines.slice(cut[1])] : [lines]) {
    const at = memoAt(part);
    for (const piece of at < 0 ? [part.join("\n")] : [part.slice(0, at).join("\n"), part.slice(at + 1).join("\n").replace(/^(?:[ \t\r]*\n)+|\s+$/g, "")]) {
      const { source, links } = marked(piece, rel, pages);
      // a long page is read in parts, as the 읽기 view draws it (wikiview.partsOf): its tables are counted the same
      for (const one of partsOf(source)) walk(unlink(markdown.parse(one.text, { wiki: true })), links);
    }
  }
  return found;
}

// "표만 새 창에서 보기" under every table of `root` (the 읽기 view, the split preview), numbered as `tablesOf` counts
// them: not the new draft beside the page, and nothing in the evidence lines. The 읽기 view draws those as rows
// (`.wk-evidence`); the preview draws them as text, so `lines` (the preview's source, one per line as its blocks'
// `data-line` count them) says which tables are there, by the same `evidenceRange`. A heading's words are not enough:
// `# 근거`, `## 근거 ##` or a second `## 근거` is not the evidence. A real link: iPad Safari opens it, and a long press
// can open it too. `address(n)` is where it leads, `press(e, n)` may change that.
export function tableLinks(root, { address, press, lines = null }) {
  if (!root) return root;
  const cut = lines && evidenceRange(lines);
  let n = 0;
  for (const node of root.querySelectorAll(".tablecard")) {
    if (node.closest(".wk-proposed, .wk-evidence")) continue;
    const line = Number(node.closest("[data-line]")?.getAttribute("data-line")) - 1;
    if (cut && line > cut[0] && line < cut[1]) continue;
    const at = ++n;
    // drawn again for a long page's later parts: the links are numbered again from the first table
    if (node.nextElementSibling?.classList.contains("wk-tblopen")) node.nextElementSibling.remove();
    node.after(h("a", { class: "wk-tblopen", href: address(at), target: "_blank", rel: "noopener", "data-key": `wk-tblopen ${at}`,
      onclick: (e) => press(e, at) }, icon("window", "s14"), "표만 새 창에서 보기", h("span", { class: "sr" }, ` (${at}번째 표)`)));
  }
  return root;
}
