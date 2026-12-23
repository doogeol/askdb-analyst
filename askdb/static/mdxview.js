// The wiki's drawing of an `.mdx` note (docs/design-mdx.md §6.3, §4.1). Nothing here runs the note: mdx.js reads it into
// a tree (an expression is read, never run), and this file draws that tree.
//   - A Markdown run goes through `ctx.runNodes(markdown, linesBefore)`: the wiki's own Markdown drawing, with the
//     links, pictures, callouts, diagrams and tables the page always had.
//   - A component the wiki can draw natively (tabs, details, steps, cards, a chart) is built with `h()` from fixed tag
//     names; every text is a text node. A prop is read as a string or a number and never becomes an attribute name.
//   - Everything else (a table, a callout, a diagram, an image, a component that is not known) is drawn from its
//     lowered Markdown, the same text the server indexes and shares.
// Never: markup built from a string, a style attribute, an address from a note that is not passed through the Markdown drawing.
import { h } from "./ui.js";
import * as mdx from "./mdx.js";
import { escapeTitle, oneLine, validDate } from "./schedule.js";

mdx.useBoards({ escapeTitle, oneLine, validDate });   // <Kanban> and <Timeline> are lowered to the boards' own fences

const KINDS = ["bar", "line", "area", "stacked", "donut", "scatter"];
const MAX_POINTS = 2000;
let counter = 0;

const pairs = (value) => (value instanceof Map ? [...value] : value && typeof value === "object" ? Object.entries(value) : []);
const isElement = (node) => node?.type === "element";
const isNumberValue = (v) => v !== null && typeof v === "object" && !Array.isArray(v) && typeof v.$n === "string";
const text = (v) => (typeof v === "string" ? v : isNumberValue(v) ? v.$n : "");
const propOf = (node, name) => {
  for (const [key, value] of pairs(node.props)) if (key === name) return value;
  return undefined;
};
const rootOf = (node) => ({ type: "root", children: [node], consts: {}, error: null });
const lowered = (node) => mdx.lower(rootOf(node)).markdown;
const numberOf = (v) => {
  const n = isNumberValue(v) ? Number(v.$n) : typeof v === "number" ? v : typeof v === "string" && v.trim() ? Number(v) : NaN;
  return Number.isFinite(n) ? n : null;
};

// The words of a note (what the screen says about it).
// NOTE_WORDS holds placeholders: %name% %line% %detail%.
export function noteText(note) {
  const word = String(mdx.NOTE_WORDS?.[note.code] ?? note.code);
  const said = word.replaceAll("%name%", String(note.name ?? "")).replaceAll("%detail%", String(note.detail ?? ""))
    .replaceAll("%line%", String(note.line ?? ""));
  return word.includes("%line%") || !note.line ? said : `${said} · ${note.line}번째 줄`;
}

// Everything a node says, as plain text (the summary of a details, the label of a tab).
function plainOf(node) {
  if (node.type === "md") return node.text;
  if (node.type === "expr") return text(node.value);
  return (node.children || []).map(plainOf).join(" ");
}

export function renderMdx(source, ctx) {
  // The editor already removed front matter. A second YAML-looking block in the body
  // must not silently shift the line numbers of all following components.
  const tree = ctx.editing && /^\uFEFF*---[ \t]*\n/.test(source)
    ? mdx.parse(" " + source) : mdx.parse(source);
  if (tree.error && !ctx.editing) return failed(tree.error, source, ctx);
  const lines = source.split("\n");
  const box = h("div", { class: "md mdx" });
  const notes = mdx.lower(tree).notes;
  if (notes.length) box.append(notesLine(notes));
  if (ctx.editing) {
    if (tree.error) box.append(opaque(1, lines.length, lines));
    else editable(box, tree.children, ctx, lines);
  } else box.append(...nodes(tree.children, ctx, lines));
  return box;
}

// The rendered children of a component may have no correspondence to their source lines
// (one <Table> can generate many rows). Make the entire region one source window.
function opaque(line, end, lines, children = []) {
  const preview = h("div", { class: "wk-mdx-preview", inert: true }, children);
  if (!preview.childNodes.length) {
    preview.append(h("pre", { class: "wk-mdx-source" }, h("code", null, lines.slice(line - 1, end).join("\n"))));
  }
  for (const node of preview.querySelectorAll("[data-line], [data-end]")) {
    node.removeAttribute("data-line");
    node.removeAttribute("data-end");
  }
  return h("div", { class: "wk-mdx-opaque", "data-line": line, "data-end": end },
    h("span", { class: "wk-mdx-label" }, "MDX · 코드 편집"), preview);
}

function editable(box, children, ctx, lines) {
  let first = 1;
  // Always parse ordinary Markdown from its exact source. The MDX reader can unescape
  // text, trim lines and replace inline expressions even in a node of type "md".
  function markdown(last) {
    if (last < first) return;
    const raw = lines.slice(first - 1, last).join("\n");
    const rendered = ctx.runNodes(raw, first - 1);
    const tokens = mdx.tokens(raw).filter(([, , kind]) => kind !== "fence");
    if (!tokens.length) { box.append(...rendered); return; }
    // The lexer returns ordered UTF-16 ranges. An inline JSX prop or comment can span
    // several apparent paragraphs. Merge intersecting line ranges before opening any.
    const spans = rendered.map((node) => ({ node, line: Number(node.dataset.line), end: Number(node.dataset.end) }));
    let row = first, edge = lines[first - 1].length, tag = null;
    function lineAt(pos) {
      while (pos > edge && row < last) edge += 1 + lines[row++].length;
      return row;
    }
    for (const [from, to, kind] of tokens) {
      const line = lineAt(from), end = lineAt(to - 1);
      if (kind === "tag" && raw[from] === "<") tag = line;
      spans.push({ line: tag || line, end });
      if (kind === "tag" && raw[to - 1] === ">") tag = null;
    }
    spans.sort((a, b) => a.line - b.line);
    for (let i = 0; i < spans.length; i++) {
      const { node, line } = spans[i];
      let end = spans[i].end;
      if (node && !(spans[i + 1]?.line <= end)) { box.append(node); continue; }
      while (spans[i + 1]?.line <= end) end = Math.max(end, spans[++i].end);
      const md = mdx.toMd(lines.slice(line - 1, end).join("\n")).markdown;
      box.append(opaque(line, end, lines, ctx.runNodes(md, line - 1)));
    }
  }
  for (let i = 0; i < children.length; i++) {
    const node = children[i];
    if (node.type === "md") continue;
    markdown(node.line - 1);
    let end = node.end;
    const preview = draw(node, ctx, lines);
    // Two components may share their closing/opening line.
    while (children[i + 1]?.line <= end && children[i + 1].type !== "md") {
      const next = children[++i];
      end = Math.max(end, next.end);
      preview.push(...draw(next, ctx, lines));
    }
    box.append(opaque(node.line, end, lines, preview));
    first = end + 1;
  }
  markdown(lines.length);
}

function notesLine(notes) {
  return h("details", { class: "wk-mdx-notes", "data-key": "wk-mdx-notes" },
    h("summary", null, `MDX 알림 ${notes.length}건`),
    h("ul", null, notes.slice(0, 200).map((note) => h("li", null, noteText(note)))));
}

// A parse error never hides the page: the source is shown as it is with the line, and `마크다운으로 보기` draws it as
// plain Markdown (the tags stay visible as typed).
function failed(error, source, ctx) {
  let raw = true;
  const body = h("div", { class: "wk-mdx-body" });
  const toggle = h("button", { type: "button", class: "btn quiet small", "data-key": "wk-mdx-raw" });
  const paint = () => {
    body.replaceChildren(...(raw ? [h("pre", { class: "wk-mdx-source" }, h("code", null, source))] : ctx.runNodes(source, 0)));
    toggle.textContent = raw ? "마크다운으로 보기" : "원문 보기";
    toggle.setAttribute("aria-pressed", String(raw));
  };
  toggle.addEventListener("click", () => { raw = !raw; paint(); });
  paint();
  return h("div", { class: "md mdx mdx-failed" },
    h("div", { class: "wk-mdx-error", role: "status", "data-key": "wk-mdx-error" },
      h("span", null, noteText({ code: "parse_error", line: error.line })), " ", toggle),
    body);
}

function nodes(list, ctx, lines) {
  const out = [];
  for (const node of list) out.push(...draw(node, ctx, lines));
  return out;
}

const viaMarkdown = (node, ctx) => ctx.runNodes(lowered(node), Math.max(0, (node.line || 1) - 1));

function draw(node, ctx, lines) {
  switch (node.type) {
    case "md": return ctx.runNodes(node.text, Math.max(0, node.line - 1));
    case "comment": return [];
    case "fragment": return nodes(node.children, ctx, lines);
    case "esm": return [esm(node)];
    case "expr": return viaMarkdown(node, ctx);
    case "fence": return viaMarkdown(node, ctx);
    case "element": return element(node, ctx, lines);
    default: return [];
  }
}

function esm(node) {
  return h("details", { class: "wk-mdx-esm" }, h("summary", null, node.kind === "export" ? "export: 실행하지 않음" : "import: 실행하지 않음"),
    h("pre", null, h("code", null, node.text)));
}

function element(node, ctx, lines) {
  const name = node.name;
  if (!node.known) return unknown(node, lines);
  switch (name) {
    case "Tabs": return tabs(node, ctx, lines) || viaMarkdown(node, ctx);
    case "Details": case "Accordion": case "details": return [details(node, ctx, lines)];
    case "Steps": return steps(node, ctx, lines) || viaMarkdown(node, ctx);
    case "Card": return [card(node, ctx, lines)];
    case "CardGrid": return [h("div", { class: "wk-mdx-grid" }, ...nodes(node.children, ctx, lines))];
    case "Chart": return chart(node, ctx) || viaMarkdown(node, ctx);
    case "div": case "span": case "sub": case "sup": case "small": return nodes(node.children, ctx, lines);
    default: return viaMarkdown(node, ctx);
  }
}

// A component the wiki does not know: its name and its source as text, nothing run.
function unknown(node, lines) {
  const shown = lines.slice(Math.max(0, node.line - 1), Math.max(node.line, node.end || node.line)).join("\n");
  return [h("div", { class: "wk-mdx-unknown", "data-key": "wk-mdx-unknown" },
    h("strong", null, noteText({ code: "unknown_component", name: node.name })),
    h("pre", null, h("code", null, shown)))];
}

// --- tabs, details, steps, cards -----------------------------------------------------------------------------------

function tabs(node, ctx, lines) {
  const items = node.children.filter((c) => isElement(c) && c.name === "Tab");
  if (!items.length || node.children.some((c) => !(isElement(c) && c.name === "Tab") && !(c.type === "comment" || (c.type === "md" && !c.text.trim())))) return null;
  const id = `mdx-tabs-${++counter}`;
  const buttons = [], panels = [];
  const select = (at, focus = false) => {
    buttons.forEach((b, i) => { b.setAttribute("aria-selected", String(i === at)); b.tabIndex = i === at ? 0 : -1; });
    panels.forEach((p, i) => { p.hidden = i !== at; });
    if (focus) buttons[at].focus();
  };
  items.forEach((tab, i) => {
    const label = text(propOf(tab, "label")) || `탭 ${i + 1}`;
    buttons.push(h("button", { type: "button", role: "tab", class: "wk-mdx-tab", id: `${id}-t${i}`, "aria-controls": `${id}-p${i}`,
      "aria-selected": String(i === 0), tabindex: i === 0 ? "0" : "-1", onclick: () => select(i),
      onkeydown: (e) => {
        const to = e.key === "ArrowRight" ? (i + 1) % items.length : e.key === "ArrowLeft" ? (i + items.length - 1) % items.length
          : e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : -1;
        if (to < 0) return;
        e.preventDefault();
        select(to, true);
      } }, label));
    panels.push(h("div", { role: "tabpanel", class: "wk-mdx-panel", id: `${id}-p${i}`, "aria-labelledby": `${id}-t${i}`,
      tabindex: "0", hidden: i !== 0 }, ...nodes(tab.children, ctx, lines)));
  });
  return [h("div", { class: "wk-mdx-tabs" }, h("div", { role: "tablist", class: "wk-mdx-tablist" }, ...buttons), ...panels)];
}

function details(node, ctx, lines) {
  const head = node.children.find((c) => isElement(c) && c.name === "summary");
  const given = text(propOf(node, "summary")) || text(propOf(node, "title"));
  const label = given || (head ? plainOf(head).trim() : "") || "자세히";
  const body = head ? node.children.filter((c) => c !== head) : node.children;
  return h("details", { class: "wk-mdx-details" }, h("summary", null, label), ...nodes(body, ctx, lines));
}

function steps(node, ctx, lines) {
  const items = node.children.filter((c) => isElement(c) && c.name === "Step");
  if (!items.length || node.children.some((c) => !(isElement(c) && c.name === "Step") && !(c.type === "comment" || (c.type === "md" && !c.text.trim())))) return null;
  return [h("ol", { class: "wk-mdx-steps" }, items.map((step) => {
    const title = text(propOf(step, "title"));
    return h("li", null, title && h("strong", { class: "wk-mdx-steptitle" }, title), ...nodes(step.children, ctx, lines));
  }))];
}

function card(node, ctx, lines) {
  const head = lowered({ ...node, children: [] }).trim();   // `**title**` or `**[title](safe href)**`: drawn as Markdown
  return h("div", { class: "wk-mdx-card" }, ...(head ? ctx.runNodes(head, Math.max(0, node.line - 1)) : []), ...nodes(node.children, ctx, lines));
}

// --- a chart ------------------------------------------------------------------------------------------------------

// {type, title, x, series: [{name, values}]} from `x` + `series` props or a `data` array of objects; null when the
// data is not of that shape (the table of the lowered Markdown is drawn instead).
function specOf(node) {
  const given = text(propOf(node, "type"));
  const kind = KINDS.includes(given) ? given : "bar";
  const out = { type: kind, title: text(propOf(node, "title")) };
  const x = propOf(node, "x"), series = propOf(node, "series"), data = propOf(node, "data");
  if (Array.isArray(x) && Array.isArray(series) && x.length <= MAX_POINTS && series.length && series.length <= 12) {
    const made = series.map((s) => ({ name: text(propOf({ props: s }, "name")), values: (propOf({ props: s }, "values") || []).map?.(numberOf) }));
    if (made.some((s) => !Array.isArray(s.values))) return null;
    return { ...out, x: x.map((v) => text(v) || (typeof v === "object" ? "" : String(v))), series: made };
  }
  if (Array.isArray(data) && data.length && data.length <= MAX_POINTS && data.every((row) => row && typeof row === "object" && !Array.isArray(row) && !isNumberValue(row))) {
    const keys = [];
    for (const row of data) for (const [key] of pairs(row)) if (!keys.includes(key)) keys.push(key);
    if (keys.length < 2 || keys.length > 13) return null;
    const get = (row, key) => pairs(row).find(([k]) => k === key)?.[1];
    return { ...out, x: data.map((row) => text(get(row, keys[0]))),
      series: keys.slice(1).map((key) => ({ name: key, values: data.map((row) => numberOf(get(row, key))) })) };
  }
  return null;
}

function chart(node, ctx) {
  if (typeof window === "undefined" || typeof window.drawChart !== "function") return null;
  const spec = specOf(node);
  if (!spec) return null;
  const code = JSON.stringify(spec);
  const longest = Math.max(2, ...(code.match(/`+/g) || []).map((run) => run.length));
  const tick = "`".repeat(longest + 1);
  return ctx.runNodes(`${tick}chart\n${code}\n${tick}`, Math.max(0, node.line - 1));
}
