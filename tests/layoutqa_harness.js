// The page the browser test loads (tests/test_layoutqa_browser.py): a markdown corpus drawn the way ask.js draws it, the
// layout gate run on it, and what a reader would see measured. The result is JSON in <pre id="qa">.
import corpus from "/corpus.js";
import { h, codeBlock } from "/static/ui.js";
import { renderText } from "/static/markdown.js";
import { diagramNode } from "/static/wikidiagram.js";
import { checkIn } from "/static/tableqa.js";

// the table of ask.js (markdownTable), calling checkIn the same way
function markdownTable(align, headCells, rows) {
  const cls = (i) => (align[i] === "right" ? "n" : align[i] === "center" ? "c" : null);
  const body = rows.map((row) => h("tr", null, row.map((cell, i) => {
    const td = h("td", { class: cls(i) }, cell);
    if (td.textContent.length > 32) td.classList.add("wrap");
    return td;
  })));
  const card = h("div", { class: "tablecard" },
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "표" },
      h("table", null,
        h("thead", null, h("tr", null, headCells.map((cell, i) => h("th", { class: cls(i), scope: "col" }, cell)))),
        h("tbody", null, body))));
  checkIn(card);
  return card;
}
const app = { base: () => "", api: async () => ({ error: "x" }) };
const ctx = { table: markdownTable, codeBlock, diagram: (t, l) => diagramNode(app, t, false, l), openExternal() {} };
const params = new URLSearchParams(location.search);
const out = document.getElementById("out");
document.body.style.margin = "8px";
out.style.width = `${params.get("w") || 720}px`;
if (params.get("dark")) document.documentElement.setAttribute("data-theme", "dark");
if (params.get("spaced")) {
  const style = document.createElement("style");
  style.textContent = ".bx-node,.bx-tag,.bx-label,.bx-layer-name{letter-spacing:1.5px!important}";
  document.head.append(style);
}
const src = corpus[params.get("c")];
out.append(...renderText(src, ctx));
checkIn(out, { now: true });   // the page's own idle check has queued the same work; this one does not wait for it
for (const figure of out.querySelectorAll("figure.bx")) figure.settle();
await new Promise((resolve) => setTimeout(resolve, 400));

const R = (e) => e.getBoundingClientRect();
// The renderer rounds bends with Q. The bounding rectangles between only M/L points
// count clear corners as collisions and miss curves that actually go through a box.
// Walk the painted path every half pixel, in the same screen coordinates as the boxes.
function crosses(line, boxes, screen = line.getScreenCTM()) {
  const length = line.getTotalLength();
  const steps = Math.max(1, Math.ceil(length * 2));
  for (let i = 0; i <= steps; i += 1) {
    const { x, y } = line.getPointAtLength(length * i / steps).matrixTransform(screen);
    if (boxes.some(b => x > b.left + 3 && x < b.right - 3 && y > b.top + 3 && y < b.bottom - 3)) return true;
  }
  return false;
}
const crossings = params.get("spaced") ? ["M0 0L0 10Q0 20 10 20L80 20", "M0 12L80 12", "M0 0Q40 24 80 0"].map(d => {
  const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
  line.setAttribute("d", d);
  return crosses(line, [{left: 20, top: 6, right: 60, bottom: 18}], document.createElementNS(line.namespaceURI, "svg").createSVGMatrix());
}) : [];
const res = [];
for (const wrap of out.querySelectorAll(".tablewrap")) {
  if (wrap.scrollWidth > wrap.clientWidth + 1 && !wrap.classList.contains("lq-scroll")) res.push(["scroll_without_hint"]);
  if (!wrap.parentNode.querySelector(":scope > .lq-note")) res.push(["table_without_note"]);
  const cards = !!wrap.closest(".tq-cards");
  for (const cell of wrap.querySelectorAll("td,th")) {
    if (cell.classList.contains("tq-clip")) continue;
    if (cell.scrollWidth > cell.clientWidth + 1) res.push(["cell_overflow", cell.textContent.slice(0, 20)]);
    for (const code of cell.querySelectorAll("code")) {
      const pieces = code.getClientRects().length;
      if (code.querySelector("wbr") && [...code.childNodes].some(n => n.nodeType === 3 && n.length < 12)) {
        res.push(["code_short_fragment", code.textContent.slice(0, 20)]);
      }
      if (pieces > 1 && code.textContent.length / pieces < 12) res.push(["code_piece_short", code.textContent.slice(0, 20)]);
    }
  }
  if (!cards) {
    const number = (t) => /^[-+]?[\d,.]*\d[\d,.]*%?$/.test(t);
    const rows = [...wrap.querySelectorAll("tbody tr")];
    for (let c = 0; c < (rows[0] ? rows[0].children.length : 0); c += 1) {   // a column of numbers is right aligned
      const cells = rows.map((tr) => tr.children[c]).filter((td) => td && td.textContent.trim());
      if (cells.length && cells.every((td) => number(td.textContent.trim()))) {
        for (const td of cells) if (getComputedStyle(td).textAlign !== "right") res.push(["number_not_right", td.textContent]);
      }
    }
    const first = wrap.querySelector("tbody tr"), ths = [...wrap.querySelectorAll("th")];
    if (first) [...first.children].forEach((td, i) => { if (ths[i] && Math.abs(R(ths[i]).left - R(td).left) > 1) res.push(["head_x", i]); });
  }
}
const walker = document.createTreeWalker(out, NodeFilter.SHOW_TEXT);
const range = document.createRange();
for (let n = walker.nextNode(); n; n = walker.nextNode()) {
  const s = n.textContent;
  for (let i = 1; i < s.length; i += 1) {
    if (!"→⇒↔▶←".includes(s[i])) continue;
    range.setStart(n, i); range.setEnd(n, i + 1);
    const a = range.getClientRects()[0];
    range.setStart(n, i - 1); range.setEnd(n, i);
    const b = range.getClientRects()[0];
    if (a && b && Math.abs(a.top - b.top) > 4) res.push(["arrow_line_start", s.slice(Math.max(0, i - 8), i + 8)]);
  }
}
for (const p of out.querySelectorAll("p, li")) if (p.scrollWidth > p.clientWidth + 1) res.push(["text_overflow", p.textContent.slice(0, 20)]);
if (out.scrollWidth > out.clientWidth + 1) res.push(["answer_hscroll"]);
for (const figure of out.querySelectorAll("figure.bx")) {
  if (!figure.querySelector(":scope > .lq-note")) res.push(["figure_without_note"]);
  const view = figure.querySelector(".bx-view"), stage = figure.querySelector(".bx-stage"), lines = figure.querySelector(".bx-lines");
  if (view.scrollWidth > view.clientWidth + 1 && !view.classList.contains("lq-scroll")) res.push(["scroll_without_hint", "figure"]);
  const at = R(stage);
  const boxes = [...stage.querySelectorAll(".bx-node")].map(R);
  for (const path of lines.querySelectorAll(".bx-line, .bx-head")) {
    const pts = [...path.getAttribute("d").matchAll(/[MLQ]([\d.-]+) ([\d.-]+)/g)].map((m) => [+m[1], +m[2]]);
    if (pts.some(([x, y]) => x < -0.5 || y < -0.5 || x > at.width + 0.5 || y > at.height + 0.5)) res.push(["route_outside_stage", path.getAttribute("class")]);
  }
  for (const tag of lines.querySelectorAll(".bx-tag")) {
    const q = R(tag);
    if (q.top < at.top - 0.5 || q.left < at.left - 0.5 || q.right > at.right + 0.5) res.push(["tag_outside_stage", tag.textContent]);
    if (boxes.some((b) => q.left < b.right && q.right > b.left && q.top < b.bottom && q.bottom > b.top)) res.push(["tag_on_node", tag.textContent]);
  }
  for (const line of lines.querySelectorAll(".bx-line")) {
    if (crosses(line, boxes)) res.push(["edge_through_node"]);
  }
}
const tables = [...out.querySelectorAll(".tablecard")].map((c) => c.qa || null);
const figures = [...out.querySelectorAll("figure.bx")].map((c) => c.qa || null);
const pre = document.createElement("pre");
pre.id = "qa";
pre.textContent = JSON.stringify({ res, tables, figures, crossings, notes: [...out.querySelectorAll(".lq-note")].map((n) => n.textContent.replace(/\s+/g, " ").trim()) });
document.body.append(pre);
