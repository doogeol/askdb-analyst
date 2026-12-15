// Diagrams in a note (design wiki more §6): the server draws the SVG, it is shown as a picture, which
// runs no script and loads nothing. The code block stays until the drawing comes, and after a refusal.
// A ```diagram fence (boxdiagram.js) is drawn here in the page instead: boxes of text, arrows in an SVG layer.
import { h, btn, codeBlock } from "./ui.js";
import { parseSpec, layersOf, isMermaid, SpecError } from "./boxdiagram.js";

const drawn = new Map();   // theme + source -> the reply, or {error}
const KEEP = 60;
let base = null, api = null;

const theme = () => (document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light");

async function ask(source) {
  const key = `${theme()}\n${source}`;
  let found = drawn.get(key);
  if (found) return found;
  try {
    found = await api(`${base}/wiki/diagram`, "POST", { source, theme: theme() });
  } catch (error) {
    if (error.code !== "diagram") return { error: error.message || String(error) };  // not kept: tried again
    found = { error: error.message };
  }
  drawn.set(key, found);
  if (drawn.size > KEEP) drawn.delete(drawn.keys().next().value);
  return found;
}

const dataUrl = (svg) => {
  let binary = "";
  for (const byte of new TextEncoder().encode(svg)) binary += String.fromCharCode(byte);
  return `data:image/svg+xml;base64,${btoa(binary)}`;
};

function codeToggle(source, lang) {
  const code = codeBlock(source, { lang });
  code.hidden = true;
  const toggle = btn("코드 보기", () => {
    code.hidden = !code.hidden;
    toggle.setAttribute("aria-expanded", String(!code.hidden));
  }, { kind: "quiet small", attrs: { "aria-expanded": "false" } });
  return [toggle, code];
}

function show(figure, source, reply) {
  if (reply.error) {
    figure.replaceChildren(codeBlock(source, { lang: "mermaid" }),
      h("p", { class: "help wk-diagram-why", role: "note" }, reply.error));
    return;
  }
  const name = source.split("\n").map((line) => line.trim()).filter((line) => line && !line.startsWith("%%"))[1] || "";
  const picture = h("img", { src: dataUrl(reply.svg), width: String(reply.width), height: String(reply.height),
    alt: `다이어그램: ${name.slice(0, 80)}` });
  figure.replaceChildren(h("div", { class: "wk-diagram-view" }, picture), ...codeToggle(source, "mermaid"));
}

function paint(figure, source, wait) {
  const held = drawn.get(`${theme()}\n${source}`);
  if (held) { show(figure, source, held); return; }
  setTimeout(async () => {
    if (wait && !figure.isConnected) return;   // the preview has moved on: nothing is asked for it
    const reply = await ask(source);
    show(figure, source, reply);
  }, wait);
}

// --- the box diagram ---------------------------------------------------------------------------------------

const NS = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs) => {
  const element = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, String(value));
  return element;
};
const r1 = (value) => Math.round(value * 10) / 10;

// The arrows, measured from where the boxes stand now. Down (or up) between layers, sideways within one.
function wire(stage, lines, spec, boxes) {
  const at = stage.getBoundingClientRect();
  if (!at.width) return;
  const place = (id) => {
    const r = boxes.get(id).getBoundingClientRect();
    return { l: r.left - at.left, r: r.right - at.left, t: r.top - at.top, b: r.bottom - at.top,
      x: (r.left + r.right) / 2 - at.left, y: (r.top + r.bottom) / 2 - at.top };
  };
  const parts = [];
  const head = (x, y, angle) => {
    const a = 7, w = 4.5, c = Math.cos(angle), s = Math.sin(angle);
    const p = [[x, y], [x - a * c + w * s, y - a * s - w * c], [x - a * c - w * s, y - a * s + w * c]];
    parts.push(svgEl("path", { d: `M${p.map(([px, py]) => `${r1(px)} ${r1(py)}`).join("L")}Z`, class: "bx-head" }));
  };
  for (const edge of spec.edges) {
    if (edge.from === edge.to) continue;
    const a = place(edge.from), b = place(edge.to);
    let start, end, c1, c2;
    if (b.t >= a.b - 1) {
      const bend = Math.max(16, (b.t - a.b) / 2);
      start = [a.x, a.b]; end = [b.x, b.t]; c1 = [a.x, a.b + bend]; c2 = [b.x, b.t - bend];
    } else if (b.b <= a.t + 1) {
      const bend = Math.max(16, (a.t - b.b) / 2);
      start = [a.x, a.t]; end = [b.x, b.b]; c1 = [a.x, a.t - bend]; c2 = [b.x, b.b + bend];
    } else {
      const right = b.l >= a.r;
      start = [right ? a.r : a.l, a.y]; end = [right ? b.l : b.r, b.y];
      const bend = Math.max(12, Math.abs(end[0] - start[0]) / 2) * (right ? 1 : -1);
      c1 = [start[0] + bend, start[1]]; c2 = [end[0] - bend, end[1]];
    }
    const pts = [start, c1, c2, end].map(([x, y]) => `${r1(x)} ${r1(y)}`);
    parts.push(svgEl("path", { d: `M${pts[0]}C${pts[1]} ${pts[2]} ${pts[3]}`, class: "bx-line" }));
    head(end[0], end[1], Math.atan2(end[1] - c2[1], end[0] - c2[0]));
    if (edge.both) head(start[0], start[1], Math.atan2(start[1] - c1[1], start[0] - c1[0]));
    if (edge.label) {
      // the middle of the curve (t = 1/2), just beside it
      const mx = (start[0] + 3 * c1[0] + 3 * c2[0] + end[0]) / 8, my = (start[1] + 3 * c1[1] + 3 * c2[1] + end[1]) / 8;
      const words = svgEl("text", { x: r1(mx + 6), y: r1(my + 4), class: "bx-tag" });
      words.textContent = edge.label;
      parts.push(words);
    }
  }
  lines.setAttribute("width", String(Math.ceil(stage.scrollWidth)));
  lines.setAttribute("height", String(Math.ceil(stage.scrollHeight)));
  lines.replaceChildren(...parts);
}

function boxView(figure, source) {
  let spec;
  try {
    spec = parseSpec(source);
  } catch (error) {
    if (!(error instanceof SpecError)) throw error;
    figure.replaceChildren(codeBlock(source, { lang: "diagram" }), h("p", { class: "help wk-diagram-why", role: "note" },
      `${error.line ? `${error.line}번째 줄: ` : ""}${error.message} 그림 대신 코드를 보여 드립니다.`));
    return;
  }
  const byId = new Map(spec.nodes.map((n) => [n.id, n]));
  const label = (id) => byId.get(id).label;
  const boxes = new Map();
  const tint = (colour) => (colour ? ` bx-c-${colour}` : "");
  const layers = layersOf(spec).map((layer) => h("section", { class: `bx-layer${layer.name ? " bx-named" : ""}${tint(layer.colour)}`,
    "aria-label": layer.name || null },
  layer.name && h("p", { class: "bx-layer-name", "aria-hidden": "true" }, layer.name),
  h("div", { class: "bx-row" }, layer.ids.map((id) => {
    const n = byId.get(id);
    const outs = spec.edges.filter((e) => e.from === id || (e.both && e.to === id))
      .map((e) => `${label(e.from === id ? e.to : e.from)}${e.label ? `(${e.label})` : ""}`);
    const ins = spec.edges.filter((e) => e.to === id && !e.both).map((e) => `${label(e.from)}${e.label ? `(${e.label})` : ""}`);
    const said = [n.label, n.note, outs.length && `다음: ${outs.join(", ")}`, ins.length && `이전: ${ins.join(", ")}`]
      .filter(Boolean).join(". ");
    const box = h("div", { class: `bx-node${tint(n.colour)}`, tabindex: "0", role: "group", "aria-label": said },
      h("span", { class: "bx-label" }, n.label), n.note && h("span", { class: "bx-note" }, n.note));
    boxes.set(id, box);
    return box;
  }))));
  const lines = svgEl("svg", { class: "bx-lines", "aria-hidden": "true", focusable: "false" });
  const stage = h("div", { class: "bx-stage" }, layers);
  stage.prepend(lines);
  const name = spec.title || "상자 다이어그램";
  figure.setAttribute("aria-label", `다이어그램: ${name}`);
  figure.replaceChildren(spec.title && h("figcaption", { class: "bx-title" }, spec.title),
    h("div", { class: "wk-diagram-view bx-view" }, stage), ...codeToggle(source, "diagram"));
  let queued = false;
  const redraw = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; if (stage.isConnected) wire(stage, lines, spec, boxes); });
  };
  new ResizeObserver(redraw).observe(stage);
  redraw();
}

// The `diagram` hook of markdown.js. `live`: the preview of the text being typed. `lang`: the fence's.
export function diagramNode(app, source, live = false, lang = "mermaid") {
  if (lang === "diagram" && !isMermaid(source)) {
    const figure = h("figure", { class: "wk-diagram bx" }, codeBlock(source, { lang: "diagram" }));
    boxView(figure, source);
    return figure;
  }
  base = app.base();
  api = app.api;
  const figure = h("figure", { class: "wk-diagram" }, codeBlock(source, { lang: "mermaid" }));
  figure.source = source;
  paint(figure, source, live ? 300 : 0);
  return figure;
}

new MutationObserver(() => {
  for (const figure of document.querySelectorAll("figure.wk-diagram")) if (figure.source) paint(figure, figure.source, 0);
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
