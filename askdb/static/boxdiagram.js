// askdb's own box diagram (a ```diagram fence): a short line-based spec that a model writes easily, read here into
// a bounded plain object. Nothing here touches the page, so it runs in a bare JavaScript engine for the tests.
//
//   제목: 주문 시스템 구조          title (optional, once)
//   [화면] #파랑                   a group: the boxes below it, up to the next [group], are one layer
//   web: 웹 화면 | 고객이 주문      a box: id, label, optional note after |, optional colour as the last word
//   web -> api: 주문 요청           an arrow (a -> b -> c chains; <-> both ways); the label after : is optional
//
// Without any [group] the boxes are put in layers by the arrows (a flow, top to bottom).

export const LIMITS = { source: 20000, lines: 400, nodes: 60, edges: 120, groups: 12, label: 80, note: 200, title: 120 };

export const COLOURS = {
  blue: "blue", 파랑: "blue", 파란색: "blue", green: "green", 초록: "green", 초록색: "green", 녹색: "green",
  orange: "orange", 주황: "orange", 주황색: "orange", red: "red", 빨강: "red", 빨간색: "red",
  purple: "purple", 보라: "purple", 보라색: "purple", teal: "teal", 청록: "teal", 청록색: "teal",
  gray: "gray", grey: "gray", 회색: "gray",
};

const ID = "[A-Za-z0-9_\\uac00-\\ud7a3][A-Za-z0-9_.\\-\\uac00-\\ud7a3]{0,39}";
const TITLE = /^(?:제목|title)\s*:\s*(.*)$/i;
const GROUP = /^\[([^\]\n]+)\]$/;
const NODE = new RegExp(`^(${ID})\\s*:\\s*(.+)$`);
const BARE = new RegExp(`^(${ID})$`);
const EDGE = new RegExp(`^(${ID})((?:\\s*<?->\\s*${ID})+)\\s*(?::\\s*(.*))?$`);
const HOP = new RegExp(`(<?->)\\s*(${ID})`, "g");

export class SpecError extends Error {
  constructor(line, message) { super(message); this.line = line; }
}

const clip = (text, most) => {
  const one = String(text).replace(/\s+/g, " ").trim();
  return one.length > most ? `${one.slice(0, most - 1)}…` : one;
};

// The colour word at the end of a line (`#파랑`), if it is one of the palette's; any other `#word` stays text.
function colourOf(text) {
  const found = /\s*#(\S+)$/.exec(text);
  if (found && COLOURS[found[1].toLowerCase()]) return [text.slice(0, found.index), COLOURS[found[1].toLowerCase()]];
  return [text, null];
}

// The spec, or a SpecError naming the line (1-based) that could not be read.
export function parseSpec(source) {
  const text = String(source ?? "");
  if (text.length > LIMITS.source) throw new SpecError(0, `다이어그램이 너무 깁니다(${LIMITS.source.toLocaleString()}자까지).`);
  const lines = text.split("\n");
  if (lines.length > LIMITS.lines) throw new SpecError(0, `다이어그램은 ${LIMITS.lines}줄까지 그립니다.`);
  const spec = { title: "", groups: [], nodes: [], edges: [] };
  const byId = new Map();
  let group = null;
  const node = (id, line) => {
    let found = byId.get(id);
    if (!found) {
      if (byId.size >= LIMITS.nodes) throw new SpecError(line, `상자는 ${LIMITS.nodes}개까지 그립니다.`);
      found = { id, label: clip(id, LIMITS.label), note: "", colour: null, group: null, line };
      byId.set(id, found);
      spec.nodes.push(found);
    }
    return found;
  };
  lines.forEach((raw, index) => {
    const number = index + 1;
    const line = raw.trim();
    if (!line || line.startsWith("%%") || line.startsWith("//")) return;
    if (/^(?:끝|end)$/i.test(line)) { group = null; return; }
    let found = TITLE.exec(line);
    if (found) { spec.title = clip(found[1], LIMITS.title); return; }
    const [bare, colour] = colourOf(line);
    found = GROUP.exec(bare.trim());
    if (found) {
      if (spec.groups.length >= LIMITS.groups) throw new SpecError(number, `묶음은 ${LIMITS.groups}개까지 그립니다.`);
      group = { name: clip(found[1], LIMITS.label), colour, index: spec.groups.length };
      spec.groups.push(group);
      return;
    }
    found = EDGE.exec(line);
    if (found) {
      const ids = [found[1]], kinds = [];
      for (const hop of found[2].matchAll(HOP)) { kinds.push(hop[1]); ids.push(hop[2]); }
      const label = found[3] ? clip(found[3], LIMITS.label) : "";
      for (let i = 0; i < kinds.length; i += 1) {
        if (spec.edges.length >= LIMITS.edges) throw new SpecError(number, `화살표는 ${LIMITS.edges}개까지 그립니다.`);
        const from = node(ids[i], number), to = node(ids[i + 1], number);
        spec.edges.push({ from: from.id, to: to.id, both: kinds[i] === "<->", label: i === kinds.length - 1 ? label : "" });
      }
      return;
    }
    found = NODE.exec(bare.trim()) || BARE.exec(bare.trim());
    if (found) {
      const made = node(found[1], number);
      const [label, note] = (found[2] ?? found[1]).split(/\s*\|\s*/, 2);
      made.label = clip(label || found[1], LIMITS.label);
      made.note = note ? clip(note, LIMITS.note) : made.note;
      made.colour = colour || made.colour;
      if (group) made.group = group.index;
      return;
    }
    throw new SpecError(number, "이 줄을 읽지 못했습니다. `id: 이름`, `[묶음]`, `a -> b` 중 하나로 씁니다.");
  });
  if (!spec.nodes.length) throw new SpecError(0, "그릴 상자가 없습니다.");
  return spec;
}

// Layers top to bottom: the groups in order (boxes of no group last), or, without groups, the boxes by the
// longest chain of arrows that reaches them (arrows that go back are not followed). Each is {name, colour, ids}.
export function layersOf(spec) {
  if (spec.groups.length) {
    const layers = spec.groups.map((g) => ({ name: g.name, colour: g.colour, ids: [] }));
    const loose = { name: "", colour: null, ids: [] };
    for (const n of spec.nodes) (n.group === null ? loose : layers[n.group]).ids.push(n.id);
    return [...layers, loose].filter((layer) => layer.ids.length || layer.name);
  }
  const out = new Map(spec.nodes.map((n) => [n.id, []]));
  for (const e of spec.edges) if (e.from !== e.to) out.get(e.from).push(e.to);
  // depth-first order; an arrow to a box still on the path goes back and is left out
  const state = new Map(), forward = new Map(spec.nodes.map((n) => [n.id, []]));
  const visit = (start) => {
    const stack = [[start, 0]];
    state.set(start, 1);
    while (stack.length) {
      const top = stack[stack.length - 1];
      const next = out.get(top[0])[top[1]++];
      if (next === undefined) { state.set(top[0], 2); stack.pop(); continue; }
      if (state.get(next) === 1) continue;
      forward.get(top[0]).push(next);
      if (!state.has(next)) { state.set(next, 1); stack.push([next, 0]); }
    }
  };
  for (const n of spec.nodes) if (!state.has(n.id)) visit(n.id);
  const rank = new Map(spec.nodes.map((n) => [n.id, 0]));
  // forward arrows make no cycle, so a box's rank settles within as many passes as there are boxes
  for (let pass = 0; pass < spec.nodes.length; pass += 1) {
    let moved = false;
    for (const [from, tos] of forward) for (const to of tos) {
      if (rank.get(to) < rank.get(from) + 1) { rank.set(to, rank.get(from) + 1); moved = true; }
    }
    if (!moved) break;
  }
  const layers = [];
  for (const n of spec.nodes) {
    const r = rank.get(n.id);
    while (layers.length <= r) layers.push({ name: "", colour: null, ids: [] });
    layers[r].ids.push(n.id);
  }
  return layers.filter((layer) => layer.ids.length);
}

// A ```diagram fence that holds a mermaid drawing is drawn as mermaid.
export const isMermaid = (source) => /^\s*(?:%%[^\n]*\n\s*)*(?:flowchart|graph|sequenceDiagram)\b/.test(String(source ?? ""));

// --- a drawing typed in characters ------------------------------------------------------------------------

export const ASKED = /다이어그램|순서도|흐름도|플로우|시퀀스|관계도|구조도|구성도|아키텍처|diagram|flow ?chart|flow|mermaid|architecture/i;

const BOX = /[─-╿]/;
const CORNER = /[┌┐└┘╔╗╚╝╭╮╰╯├┤┬┴┼]/;
const ASCII_EDGE = /^\s*[+*][-=]{3,}[+*]|[+*][-=]{3,}[+*]\s*$/;
const ARROWS = /-->|->|==>|<--|<-|[→←↑↓▶▼◀▲]/;
const STEM = /^\s*(?:[|│vV↓▼^↑▲]\s*)+$/;

// True when `text` (an answer in Markdown) draws boxes or a flow with characters, outside the fences askdb draws
// (diagram, mermaid). Plain prose with an arrow or two, and Markdown tables, are not drawings.
export function textArt(text) {
  const kept = [];
  let fence = null, lang = "";
  for (const line of String(text ?? "").split("\n")) {
    const open = /^\s*(`{3,}|~{3,})\s*([\w-]*)/.exec(line);
    if (!fence && open) { fence = open[1]; lang = open[2].toLowerCase(); continue; }
    if (fence && line.trim().startsWith(fence)) { fence = null; continue; }
    if (fence && (lang === "diagram" || lang === "mermaid")) continue;
    kept.push({ line, code: !!fence });
  }
  const boxed = kept.filter((k) => BOX.test(k.line));
  if (boxed.length >= 3 && boxed.some((k) => CORNER.test(k.line))) return true;
  if (kept.filter((k) => ASCII_EDGE.test(k.line)).length >= 2) return true;
  const code = kept.filter((k) => k.code);
  return code.filter((k) => ARROWS.test(k.line)).length >= 2 && code.some((k) => STEM.test(k.line));
}
