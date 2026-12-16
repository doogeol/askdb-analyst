// Diagrams in a note (design wiki more §6): the server draws the SVG (askdb/diagram_svg.py, the same drawing the
// share files and reports carry), it is shown as a picture, which runs no script and loads nothing. The code block
// stays until the drawing comes, and after a refusal. A ```diagram fence (boxdiagram.js) is drawn here in the page
// instead, in the same look: boxes of text that can be focused and read, arrows at right angles in an SVG layer.
import { h, btn, codeBlock } from "./ui.js";
import { parseSpec, layersOf, directionOf, isMermaid, SpecError } from "./boxdiagram.js";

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
  if (reply.error && figure.failed) {   // an answer in the chat: its own note, never the code as the picture
    figure.replaceChildren(figure.failed(reply.error));
    return;
  }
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

// A line through `pts` at right angles, each bend rounded (r = 8), as askdb/diagram_svg.py draws them.
function elbow(pts) {
  let d = `M${r1(pts[0][0])} ${r1(pts[0][1])}`;
  for (let i = 1; i < pts.length - 1; i += 1) {
    const [ax, ay] = pts[i - 1], [bx, by] = pts[i], [cx, cy] = pts[i + 1];
    const first = Math.hypot(bx - ax, by - ay) || 1, second = Math.hypot(cx - bx, cy - by) || 1;
    const r = Math.min(8, first / 2, second / 2);
    d += `L${r1(bx - ((bx - ax) / first) * r)} ${r1(by - ((by - ay) / first) * r)}`
      + `Q${r1(bx)} ${r1(by)} ${r1(bx + ((cx - bx) / second) * r)} ${r1(by + ((cy - by) / second) * r)}`;
  }
  const last = pts[pts.length - 1];
  return `${d}L${r1(last[0])} ${r1(last[1])}`;
}

// The point `by` px back from `p` toward `q`: a line stops under its arrowhead.
const back = (p, q, by) => {
  const d = Math.hypot(q[0] - p[0], q[1] - p[1]) || 1, k = Math.min(by, d / 2) / d;
  return [p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k];
};

// The arrows, measured from where the boxes stand now. Down (or up) between layers, sideways within one; each
// arrow has its own attach point on a box's side, spread in the order of where the other end is. `across`: the
// layers stand left to right (a long, narrow flow), so an arrow to a box beside it leaves sideways.
function wire(stage, lines, spec, boxes, across) {
  const at = stage.getBoundingClientRect();
  if (!at.width) return;
  const placed = new Map();
  const place = (id) => {
    if (!placed.has(id)) {
      const r = boxes.get(id).getBoundingClientRect();
      placed.set(id, { l: r.left - at.left, r: r.right - at.left, t: r.top - at.top, b: r.bottom - at.top,
        x: (r.left + r.right) / 2 - at.left, y: (r.top + r.bottom) / 2 - at.top });
    }
    return placed.get(id);
  };
  const parts = [];
  const head = (tip, from) => {
    const angle = Math.atan2(tip[1] - from[1], tip[0] - from[0]);
    const a = 8, w = 3.5, c = Math.cos(angle), s = Math.sin(angle);
    const [x, y] = tip;
    const p = [[x, y], [x - a * c + w * s, y - a * s - w * c], [x - a * c - w * s, y - a * s + w * c]];
    parts.push(svgEl("path", { d: `M${p.map(([px, py]) => `${r1(px)} ${r1(py)}`).join("L")}Z`, class: "bx-head" }));
  };
  const plans = [], sides = new Map();
  const want = (id, side, key, other) => {
    const k = `${id}\n${side}`;
    if (!sides.has(k)) sides.set(k, []);
    sides.get(k).push({ key, other });
  };
  spec.edges.forEach((edge, i) => {
    if (edge.from === edge.to) return;
    const a = place(edge.from), b = place(edge.to);
    let out, inn;
    if (across && (b.l >= a.r - 1 || b.r <= a.l + 1)) {
      out = b.l >= a.r - 1 ? "r" : "l"; inn = out === "r" ? "l" : "r";
    } else if (b.t >= a.b - 1) { out = "b"; inn = "t"; } else if (b.b <= a.t + 1) { out = "t"; inn = "b"; } else {
      out = b.l >= a.r ? "r" : "l"; inn = out === "r" ? "l" : "r";
    }
    const upright = out === "b" || out === "t";
    plans.push({ edge, i, upright, out, inn, a, b });
    want(edge.from, out, `${i}a`, upright ? b.x : b.y);
    want(edge.to, inn, `${i}b`, upright ? a.x : a.y);
  });
  const port = new Map();
  for (const [k, list] of sides) {
    const [id, side] = k.split("\n");
    const r = place(id);
    list.sort((p, q) => p.other - q.other);
    list.forEach((p, n) => {
      const f = (n + 1) / (list.length + 1);
      if (side === "t" || side === "b") {
        const m = Math.min(8, (r.r - r.l) / 4);
        port.set(p.key, [r.l + m + (r.r - r.l - 2 * m) * f, side === "t" ? r.t : r.b]);
      } else {
        const m = Math.min(8, (r.b - r.t) / 4);
        port.set(p.key, [side === "l" ? r.l : r.r, r.t + m + (r.b - r.t - 2 * m) * f]);
      }
    });
  }
  // A line that would pass behind another box goes round instead: a corridor right of every box for one
  // between layers, the gap above the row for one within a layer.
  const every = [...boxes.keys()].map(place);
  const behind = (pts, own) => pts.slice(1).some((q, k) => {
    const p = pts[k];
    const x0 = Math.min(p[0], q[0]), x1 = Math.max(p[0], q[0]), y0 = Math.min(p[1], q[1]), y1 = Math.max(p[1], q[1]);
    return every.some((r) => !own.includes(r) && x0 < r.r - 2 && x1 > r.l + 2 && y0 < r.b - 2 && y1 > r.t + 2);
  });
  let lane = 0;
  for (const { edge, i, upright, out, inn, a, b } of plans) {
    const start = port.get(`${i}a`), end = port.get(`${i}b`);
    const mid = upright ? (start[1] + end[1]) / 2 : (start[0] + end[0]) / 2;
    let pts = upright ? [start, [start[0], mid], [end[0], mid], end] : [start, [mid, start[1]], [mid, end[1]], end];
    if (Math.abs(start[upright ? 0 : 1] - end[upright ? 0 : 1]) < 0.5) pts = [start, end];   // straight
    let round = false;
    if (behind(pts, [a, b])) {
      round = true;
      if (upright) {
        const side = Math.max(...every.map((r) => r.r)) + 20 + 12 * lane;
        lane += 1;
        const s1 = [start[0], start[1] + (out === "b" ? 14 : -14)], e1 = [end[0], end[1] + (inn === "t" ? -14 : 14)];
        pts = [start, s1, [side, s1[1]], [side, e1[1]], e1, end];
      } else {
        const over = Math.min(a.t, b.t) - 14;
        const s1 = [start[0] + (out === "r" ? 10 : -10), start[1]], e1 = [end[0] + (inn === "l" ? -10 : 10), end[1]];
        pts = [start, s1, [s1[0], over], [e1[0], over], e1, end];
      }
    }
    const drawn = pts.map((p) => [...p]);
    drawn[drawn.length - 1] = back(end, pts[pts.length - 2], 6);
    if (edge.both) drawn[0] = back(start, pts[1], 6);
    const way = edge["style"] || "solid";   // solid, dashed (~>) or dotted (..>), read by its key
    parts.push(svgEl("path", { d: elbow(drawn), class: `bx-line${way !== "solid" ? ` bx-line-${way}` : ""}` }));
    head(end, pts[pts.length - 2]);
    if (edge.both) head(start, pts[1]);
    if (edge.label) {
      // beside the middle run of the line: above a level run, right of an upright one
      const [p, q] = round ? [pts[2], pts[3]] : pts.length === 4 ? [pts[1], pts[2]] : [pts[0], pts[1]];
      const level = Math.abs(p[1] - q[1]) < 0.5;
      const words = svgEl("text", level
        ? { x: r1((p[0] + q[0]) / 2), y: r1(p[1] - 7), "text-anchor": "middle", class: "bx-tag" }
        : { x: r1(p[0] + 8), y: r1((p[1] + q[1]) / 2 + 4), class: "bx-tag" });
      words.textContent = edge.label;
      parts.push(words);
    }
  }
  // a name or note cut to three lines: the box shows the whole of it on hover
  for (const box of boxes.values()) {
    const cut = [...box.children].some((part) => part.scrollHeight > part.clientHeight + 1);
    if (cut) box.setAttribute("title", box.full); else box.removeAttribute("title");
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
    if (figure.failed) {
      figure.replaceChildren(figure.failed(`${error.line ? `${error.line}번째 줄: ` : ""}${error.message}`));
      return;
    }
    figure.replaceChildren(codeBlock(source, { lang: "diagram" }), h("p", { class: "help wk-diagram-why", role: "note" },
      `${error.line ? `${error.line}번째 줄: ` : ""}${error.message} 그림 대신 코드를 보여 드립니다.`));
    return;
  }
  const byId = new Map(spec.nodes.map((n) => [n.id, n]));
  const label = (id) => byId.get(id).label;
  const boxes = new Map();
  const tint = (colour) => (colour ? ` bx-c-${colour}` : "");
  const role = (name) => (name && name !== "process" ? ` bx-r-${name}` : "");
  const order = layersOf(spec);
  const across = directionOf(spec, order) === "LR";
  const layers = order.map((layer) => h("section", { class: `bx-layer${layer.name ? " bx-named" : ""}${tint(layer.colour)}`,
    "aria-label": layer.name || null },
  layer.name && h("p", { class: "bx-layer-name", "aria-hidden": "true" }, layer.name),
  h("div", { class: "bx-row" }, layer.ids.map((id) => {
    const n = byId.get(id);
    const outs = spec.edges.filter((e) => e.from === id || (e.both && e.to === id))
      .map((e) => `${label(e.from === id ? e.to : e.from)}${e.label ? `(${e.label})` : ""}`);
    const ins = spec.edges.filter((e) => e.to === id && !e.both).map((e) => `${label(e.from)}${e.label ? `(${e.label})` : ""}`);
    const kind = n.role && n.role !== "process" ? globalThis.askdbLook?.roles?.[n.role]?.label : "";   // look.js
    const said = [n.label, kind, n.note, outs.length && `다음: ${outs.join(", ")}`, ins.length && `이전: ${ins.join(", ")}`]
      .filter(Boolean).join(". ");
    const box = h("div", { class: `bx-node${tint(n.colour)}${role(n.role)}`, tabindex: "0", role: "group", "aria-label": said },
      h("span", { class: "bx-label" }, n.label), n.note && h("span", { class: "bx-note" }, n.note));
    box.full = [n.label, n.note].filter(Boolean).join(" — ");
    boxes.set(id, box);
    return box;
  }))));
  const lines = svgEl("svg", { class: "bx-lines", "aria-hidden": "true", focusable: "false" });
  const stage = h("div", { class: `bx-stage${across ? " bx-lr" : ""}` }, layers);
  stage.prepend(lines);
  const name = spec.title || "상자 다이어그램";
  figure.setAttribute("aria-label", `다이어그램: ${name}`);
  figure.replaceChildren(spec.title && h("figcaption", { class: "bx-title" }, spec.title),
    h("div", { class: "wk-diagram-view bx-view" }, stage), ...codeToggle(source, "diagram"));
  let queued = false;
  const redraw = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; if (stage.isConnected) wire(stage, lines, spec, boxes, across); });
  };
  new ResizeObserver(redraw).observe(stage);
  redraw();
}

// The `diagram` hook of markdown.js. `live`: the preview of the text being typed. `lang`: the fence's.
// `failed(why) -> Node`: what a drawing that cannot be drawn shows instead (the chat's note and 다시 그리기);
// without it the code stays with the reason under it (the wiki, where the code is being written).
export function diagramNode(app, source, live = false, lang = "mermaid", { failed } = {}) {
  if (lang === "diagram" && !isMermaid(source)) {
    const figure = h("figure", { class: "wk-diagram bx" }, codeBlock(source, { lang: "diagram" }));
    figure.failed = failed;
    boxView(figure, source);
    return figure;
  }
  base = app.base();
  api = app.api;
  const figure = h("figure", { class: "wk-diagram" }, failed ? h("p", { class: "help" }, "그림을 그리는 중…")
    : codeBlock(source, { lang: "mermaid" }));
  figure.failed = failed;
  figure.source = source;
  paint(figure, source, live ? 300 : 0);
  return figure;
}

new MutationObserver(() => {
  for (const figure of document.querySelectorAll("figure.wk-diagram")) if (figure.source) paint(figure, figure.source, 0);
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
