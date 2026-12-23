// The mind map on the page (design mindmap §12.1, §12.2): the inline figure, the large view, the renderer with its pan and
// zoom (the viewBox attribute), search, the details drawer, the minimap and the exports. Labels, summaries and
// sources reach the DOM only as text nodes; positions are attributes (transform, d, viewBox), states are classes.
import { h, icon, btn, openDialog, openMenu, toast, num, codeBlock } from "./ui.js";
import { layout, ROOT, NODE } from "./mindmaplayout.js";
import * as M from "./mindmapmodel.js";
import { createEditor } from "./mindmapedit.js";
import * as jobs from "./mindmapjobs.js";

const NS = "http://www.w3.org/2000/svg";
const BAD = "마인드맵을 그리지 못했습니다. 코드는 그대로 둡니다.";
export const s = (tag, attrs, ...children) => {
  const node = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) if (value !== null && value !== undefined && value !== false) node.setAttribute(key, String(value));
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
};

const toneOf = (n) => (n.more ? "gray" : n.depth === 0 ? "acc" : M.TONES[n.branch % M.TONES.length]);
const round = (v) => Math.round(v * 1000) / 1000;
const MIN_K = 0.25, MAX_K = 3, FIT_MIN = 0.5, FIT_MAX = 1.5, GROW = 24;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

// --- the renderer -----------------------------------------------------------------------------------------------

// `hooks`: {click(id), double(id), details(id), plus(id), key(e) -> bool, nodeDown(e, id), view()}.
// `wheel`: "ctrl" (the page keeps scrolling unless Ctrl/Cmd is held) or "always".
export function createView(app, { tree, wheel = "ctrl", hooks = {}, minimap = true, inline = false }) {
  const state = { tree, open: M.defaultOpen(tree), all: new Set(), mode: tree.layout || "auto", selected: null, hits: [], now: -1,
    proposed: new Set(), off: new Set(), editing: false, out: null, finding: false };
  const els = new Map(), linkEls = new Map();
  const linksG = s("g", { class: "mm-links" }), nodesG = s("g", { class: "mm-nodes" });
  const svg = s("svg", { class: "mm-svg", role: "tree", "aria-label": `마인드맵: ${tree.title}`, tabindex: "-1" }, linksG, nodesG);
  const stage = h("div", { class: inline ? "mm-stage mm-flow" : "mm-stage" }, svg);
  let size = { w: 0, h: 0 }, cx = 0, cy = 0, k = 1, fitted = false;
  let overview = false, lastWidth = 0;

  // A map in the reader gets the height of all its visible branches, including after folding or
  // zooming. Use the SVG's intrinsic dimensions so the reader owns the vertical scroll.
  const reader = () => stage.closest(".thread,.wk-scroll,.wk-stage,.wk-preview");
  function sizeInline() {
    const w = state.out.width + 2 * GROW, h = state.out.height + 2 * GROW;
    if (overview && stage.clientWidth) {
      const pane = reader();
      const room = Math.min(innerHeight, pane?.getBoundingClientRect().height || innerHeight);
      const scale = stage.getBoundingClientRect().width / stage.clientWidth || 1;
      const tools = stage.previousElementSibling?.getBoundingClientRect().height || 0;
      const caption = stage.parentElement?.querySelector("figcaption")?.getBoundingClientRect().height || 0;
      k = Math.min(1, stage.clientWidth / w, Math.max(72, room - tools - caption - 12) / scale / h);
    }
    size = { w: Math.ceil(w * k), h: Math.ceil(h * k) };
    svg.setAttribute("width", String(size.w));
    svg.setAttribute("height", String(size.h));
    svg.setAttribute("viewBox", `${-GROW} ${-GROW} ${w} ${h}`);
  }

  // At the top of a tall tree only the outer leaves may be visible. Opening at x=0 on a
  // phone would then show blank paper until the reader scrolled halfway down to the root.
  function firstBranch() {
    if (size.w <= stage.clientWidth) return;
    const first = state.out.nodes.reduce((a, b) => a.y <= b.y ? a : b);
    stage.scrollLeft = (first.x + first.w / 2 + GROW) * k - stage.clientWidth / 2;
  }

  function zoomInline(next, px, py) {
    // Keep the pointer over the same position even with wiki zoom applied. A toolbar zoom leaves
    // the toolbar in place, centring horizontally on the current reading position.
    const old = svg.getBoundingClientRect(), r = stage.getBoundingClientRect();
    const x = r.left + (px ?? r.width / 2), y = r.top + (py ?? 0);
    overview = false;
    k = next;
    sizeInline();
    if (!old.width || !old.height) return;
    const now = svg.getBoundingClientRect();
    stage.scrollLeft += (now.left + (x - old.left) * now.width / old.width - x) * stage.clientWidth / r.width;
    const pane = reader();
    if (py != null && pane) pane.scrollTop += now.top + (y - old.top) * now.height / old.height - y;
  }

  // --- the view box: centre and scale, the box always has the stage's own shape ---
  const apply = () => {
    if (!size.w || !size.h) return;
    const w = size.w / k, hh = size.h / k;
    svg.setAttribute("viewBox", `${round(cx - w / 2)} ${round(cy - hh / 2)} ${round(w)} ${round(hh)}`);
    mini.update();
    hooks.view?.();
  };
  const toSvg = (clientX, clientY) => {
    const r = stage.getBoundingClientRect();
    return { x: cx + (clientX - r.left - size.w / 2) / k, y: cy + (clientY - r.top - size.h / 2) / k };
  };
  const rootBox = () => state.out?.nodes.find((n) => n.id === state.tree.root.id);
  function fit() {
    if (!state.out) return;
    if (inline) {
      overview = true;
      sizeInline();
      stage.scrollIntoView({ block: "nearest", inline: "nearest" });
      return;
    }
    if (!size.w) { fitted = false; return; }
    const { width, height } = state.out;
    const want = Math.min(size.w / (width + 2 * GROW), size.h / (height + 2 * GROW));
    if (want < FIT_MIN) {
      const r = rootBox();
      k = FIT_MIN;
      cx = r.x + r.w / 2;
      cy = r.cy;
    } else {
      k = Math.min(want, FIT_MAX);
      cx = width / 2;
      cy = height / 2;
    }
    fitted = true;
    apply();
  }
  function zoomAt(factor, px, py) {
    if (!size.w) return;
    const next = clamp(k * factor, inline ? Math.min(k, MIN_K) : MIN_K, MAX_K);
    if (inline) { zoomInline(next, px, py); return; }
    px ??= size.w / 2;
    py ??= size.h / 2;
    const ax = cx + (px - size.w / 2) / k, ay = cy + (py - size.h / 2) / k;
    k = next;
    cx = ax - (px - size.w / 2) / k;
    cy = ay - (py - size.h / 2) / k;
    apply();
  }
  const pan = (dx, dy) => {
    if (inline) { stage.scrollLeft += dx; return; }
    cx += dx / k; cy += dy / k; apply();
  };
  function centerOn(id) {
    if (inline) { els.get(id)?.g.scrollIntoView({ block: "nearest", inline: "nearest" }); return; }
    const n = state.out?.nodes.find((x) => x.id === id);
    if (!n || !size.w) return;
    const w = size.w / k, hh = size.h / k;
    const inside = n.x > cx - w / 2 + 8 && n.x + n.w < cx + w / 2 - 8 && n.y > cy - hh / 2 + 8 && n.y + n.h < cy + hh / 2 - 8;
    if (inside) return;
    cx = n.x + n.w / 2;
    cy = n.cy;
    apply();
  }
  // where a node is, in pixels of the stage (the rename box is put there)
  const boxOf = (id) => {
    const n = state.out?.nodes.find((x) => x.id === id);
    if (!n) return null;
    const w = size.w / k, hh = size.h / k;
    return { x: (n.x - (cx - w / 2)) * k, y: (n.y - (cy - hh / 2)) * k, w: n.w * k, h: n.h * k };
  };

  // --- drawing ---
  const infoOf = () => M.index(state.tree);
  const nodeLabel = (n, node) => {
    if (!node) return n.lines.join(" ");
    return `${node.label}${node.summary ? `. ${node.summary}` : ""}${node.children.length ? `, 하위 ${node.children.length}개` : ""}${state.proposed.has(node.id) ? ", 제안" : ""}`;
  };

  function content(g, n, node) {
    const kind = n.depth === 0 ? ROOT : NODE;
    const parts = [s("rect", { rx: 8, width: n.w, height: n.h }),
      s("text", { x: n.w / 2, y: kind.padY + kind.line * 0.72 }, n.lines.map((line, i) => s("tspan", { x: n.w / 2, dy: i ? kind.line : 0 }, line)))];
    if (n.truncated && node) parts.push(s("title", {}, node.label));
    const out = n.side === "left" ? -1 : 1, base = out > 0 ? n.w + 11 : -11;
    const total = node ? node.children.length : 0;
    let at = base;
    if (total) {
      parts.push(s("g", { class: "mm-knob", role: "button", tabindex: "-1", "aria-label": n.hidden ? `하위 ${n.hidden}개 펼치기` : "하위 접기",
        transform: `translate(${at} ${n.h / 2})` }, s("circle", { r: 9 }), s("text", { y: 4 }, n.hidden ? String(n.hidden) : "−")));
      at += 22 * out;
    }
    if (state.editing && !n.more) {
      parts.push(s("g", { class: "mm-plus", role: "button", tabindex: "-1", "aria-label": "하위 가지 추가", transform: `translate(${at} ${n.h / 2})` },
        s("circle", { r: 9 }), s("text", { y: 4 }, "+")));
      parts.push(s("g", { class: "mm-info", role: "button", tabindex: "-1", "aria-label": "자세히 보기", transform: `translate(${at + 22 * out} ${n.h / 2})` },
        s("circle", { r: 9 }), s("text", { y: 4 }, "i")));
    }
    g.replaceChildren(...parts);
  }

  function redraw() {
    const out = layout(state.tree, { open: state.open, all: state.all, mode: state.mode });
    state.out = out;
    const info = infoOf();
    const byId = new Map(out.nodes.map((n) => [n.id, n]));
    const seen = new Set();
    for (const l of out.links) {
      const key = `${l.from}>${l.to}`;
      seen.add(key);
      const child = byId.get(l.to);
      const d = `M ${l.x1} ${l.y1} C ${l.mx} ${l.y1} ${l.mx} ${l.y2} ${l.x2} ${l.y2}`;
      const cls = `mm-link mm-t-${toneOf(child)}${state.proposed.has(l.to) ? " mm-proposed" : ""}`;
      let p = linkEls.get(key);
      if (!p) { p = s("path", { class: `${cls} mm-enter`, d }); linkEls.set(key, p); linksG.append(p); }
      else { if (p.getAttribute("d") !== d) p.setAttribute("d", d); if (p.getAttribute("class") !== cls) p.setAttribute("class", cls); }
    }
    for (const [key, p] of linkEls) if (!seen.has(key)) { p.remove(); linkEls.delete(key); }
    const alive = new Set();
    const current = byId.has(state.selected) ? state.selected : out.nodes[0].id;
    for (const n of out.nodes) {
      alive.add(n.id);
      const node = n.more ? null : info.get(n.id)?.node;
      const sig = [n.x, n.y, n.w, n.h, n.lines.join("\n"), n.truncated, n.hidden, n.side, n.depth, state.editing, node ? node.children.length : 0].join("|");
      const cls = ["mm-node", `mm-t-${toneOf(n)}`, n.depth === 0 && "is-root", n.more && "mm-more", state.proposed.has(n.id) && "mm-proposed",
        state.off.has(n.id) && "mm-off", state.selected === n.id && "is-selected", state.hits.includes(n.id) && "mm-hit",
        state.hits[state.now] === n.id && "mm-hit-now"].filter(Boolean).join(" ");
      let entry = els.get(n.id);
      if (!entry) {
        const g = s("g", { class: `${cls} mm-enter`, role: "treeitem", "data-id": n.id });
        entry = { g, sig: "" };
        els.set(n.id, entry);
        nodesG.append(g);
      }
      const { g } = entry;
      if (entry.sig !== sig) { content(g, n, node); entry.sig = sig; }
      g.setAttribute("transform", `translate(${n.x} ${n.y})`);
      if (g.getAttribute("class").replace(" mm-enter", "") !== cls) g.setAttribute("class", cls);
      g.setAttribute("aria-level", String(n.depth + 1));
      if (node?.children.length) g.setAttribute("aria-expanded", String(!n.hidden)); else g.removeAttribute("aria-expanded");
      g.setAttribute("aria-label", nodeLabel(n, node));
      g.setAttribute("tabindex", n.id === current ? "0" : "-1");
    }
    for (const [id, entry] of els) if (!alive.has(id)) { entry.g.remove(); els.delete(id); }
    svg.classList.toggle("is-finding", state.finding && state.hits.length > 0);
    svg.classList.toggle("mm-editing", state.editing);
    svg.setAttribute("aria-label", `마인드맵: ${state.tree.title}`);
    if (inline) { sizeInline(); return; }
    mini.draw();
    if (size.w && !fitted) fit(); else mini.update();
  }

  // --- the minimap (§12.2): one rect per visible node and the viewport ---
  const mini = (() => {
    const box = s("svg", { class: "mm-mini", width: 180, height: 120, role: "img", "aria-label": "미니맵" });
    const rects = s("g", {}), now = s("rect", { class: "mm-mini-view" });
    box.append(rects, now);
    const scale = () => {
      const out = state.out;
      if (!out) return null;
      const m = Math.min(180 / out.width, 120 / out.height);
      return { m, ox: (180 - out.width * m) / 2, oy: (120 - out.height * m) / 2 };
    };
    const move = (e) => {
      const f = scale(), r = box.getBoundingClientRect();
      if (!f || !r.width) return;
      cx = ((e.clientX - r.left) * (180 / r.width) - f.ox) / f.m;
      cy = ((e.clientY - r.top) * (120 / r.height) - f.oy) / f.m;
      apply();
    };
    let held = false;
    box.addEventListener("pointerdown", (e) => { held = true; box.setPointerCapture?.(e.pointerId); move(e); e.stopPropagation(); });
    box.addEventListener("pointermove", (e) => { if (held) move(e); });
    for (const name of ["pointerup", "pointercancel"]) box.addEventListener(name, () => { held = false; });
    return {
      el: box,
      draw() {
        const f = scale();
        if (!f) return;
        box.setAttribute("viewBox", "0 0 180 120");
        rects.replaceChildren(...state.out.nodes.map((n) => s("rect", { class: `mm-t-${toneOf(n)}`, x: round(f.ox + n.x * f.m), y: round(f.oy + n.y * f.m),
          width: Math.max(1, round(n.w * f.m)), height: Math.max(1, round(n.h * f.m)) })));
      },
      update() {
        const f = scale();
        if (!f || !size.w) return;
        const w = size.w / k, hh = size.h / k;
        now.setAttribute("x", String(round(f.ox + (cx - w / 2) * f.m)));
        now.setAttribute("y", String(round(f.oy + (cy - hh / 2) * f.m)));
        now.setAttribute("width", String(round(w * f.m)));
        now.setAttribute("height", String(round(hh * f.m)));
      },
    };
  })();

  // --- folding ---
  function reveal(id) {
    const found = infoOf().get(id);
    if (!found) return;
    for (let at = found; at.parent; at = infoOf().get(at.parent.id)) {
      state.open.add(at.parent.id);
      const i = at.parent.children.indexOf(at.node);
      if (i >= M.SHOW_CHILDREN - 1 && at.parent.children.length > M.SHOW_CHILDREN) state.all.add(at.parent.id);
    }
  }
  const toggle = (id) => {
    if (state.open.has(id)) state.open.delete(id); else state.open.add(id);
    redraw();
    hooks.fold?.(id);
  };
  const expandAll = () => {
    state.open = new Set([...M.walk(state.tree)].filter(([n]) => n.children.length).map(([n]) => n.id));
    if (inline) state.all = new Set(state.open);
    redraw();
    if (inline) firstBranch(); else fit();
  };
  const collapseAll = () => {
    state.open = new Set([state.tree.root.id]);
    if (inline) state.all.clear();
    redraw();
    if (!inline) fit();
  };

  function select(id, { focus = false } = {}) {
    state.selected = id;
    redraw();
    if (focus) focusNode(id);
    hooks.select?.(id);
  }
  function focusNode(id) {
    const entry = els.get(id);
    if (!entry) return;
    entry.g.focus({ preventScroll: true });
    centerOn(id);
  }

  // --- search ---
  function setFind(text) {
    const hits = M.find(state.tree, text);
    state.hits = hits;
    state.now = hits.length ? 0 : -1;
    state.finding = !!text.trim();
    for (const id of hits) reveal(id);
    redraw();
    if (hits.length) centerOn(hits[0]);
    return hits.length;
  }
  function stepFind(dir) {
    if (!state.hits.length) return -1;
    state.now = (state.now + dir + state.hits.length) % state.hits.length;
    redraw();
    centerOn(state.hits[state.now]);
    return state.now;
  }

  // --- keyboard on the nodes (§12.2) ---
  function column(n) {
    return state.out.nodes.filter((x) => x.depth === n.depth && x.side === n.side).sort((a, b) => a.y - b.y);
  }
  function key(e) {
    if (hooks.key?.(e)) return;
    if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest?.("input, textarea")) return;
    const g = e.target.closest?.(".mm-node");
    const id = g?.getAttribute("data-id");
    const n = id && state.out.nodes.find((x) => x.id === id);
    if (e.key === "+" || e.key === "=") { e.preventDefault(); zoomAt(1.25); return; }
    if (e.key === "-" || e.key === "_") { e.preventDefault(); zoomAt(0.8); return; }
    if (e.key === "0") { e.preventDefault(); fit(); return; }
    if (!n) {
      if (inline && (e.key === "ArrowUp" || e.key === "ArrowDown")) return;
      const step = 60;
      const move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
      if (move) { e.preventDefault(); pan(...move); }
      return;
    }
    const root = n.depth === 0, node = M.index(state.tree).get(id)?.node;
    const left = n.side === "left";
    const toChild = (side) => {
      if (n.more || !node?.children.length) return;
      if (n.hidden) { state.open.add(id); redraw(); }
      const kids = state.out.links.filter((l) => l.from === id).map((l) => state.out.nodes.find((x) => x.id === l.to));
      const first = kids.find((x) => (root ? x.side === side : true));
      if (first) select(first.id, { focus: true });
    };
    const toParent = () => {
      const link = state.out.links.find((l) => l.to === id);
      if (link) select(link.from, { focus: true });
    };
    const inward = (side) => {  // the arrow that points away from the root on this node's side
      if (root) return toChild(side);
      if ((side === "right") === !left) return toChild(side);
      if (!n.hidden && node?.children.length && !n.more) { toggle(id); focusNode(id); return; }
      toParent();
    };
    switch (e.key) {
      case "ArrowRight": e.preventDefault(); inward("right"); break;
      case "ArrowLeft": e.preventDefault(); inward("left"); break;
      case "ArrowDown": case "ArrowUp": {
        e.preventDefault();
        const col = column(n), at = col.findIndex((x) => x.id === id) + (e.key === "ArrowDown" ? 1 : -1);
        if (col[at]) select(col[at].id, { focus: true });
        break;
      }
      case "Home": e.preventDefault(); select(state.tree.root.id, { focus: true }); break;
      case " ": e.preventDefault(); if (n.more) { state.all.add(id.replace(/:more$/, "")); redraw(); } else if (node?.children.length) { toggle(id); focusNode(id); } break;
      case "Enter": e.preventDefault(); if (n.more) { state.all.add(id.replace(/:more$/, "")); redraw(); } else hooks.details?.(id); break;
      default:
    }
  }
  stage.addEventListener("keydown", key);

  // --- pointer: pan with one finger or the mouse, pinch with two ---
  const pointers = new Map();
  let drag = null, pinch = null;
  svg.addEventListener("pointerdown", (e) => {
    const onNode = e.target.closest?.(".mm-node");
    if (onNode) { hooks.nodeDown?.(e, onNode.getAttribute("data-id")); return; }
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    svg.setPointerCapture?.(e.pointerId);
    if (pointers.size === 1) drag = { x: e.clientX, y: e.clientY, cx, cy, left: stage.scrollLeft };
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinch = { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, k };
      drag = null;
    }
    svg.classList.add("is-panning");
  });
  svg.addEventListener("pointermove", (e) => {
    if (!pointers.has(e.pointerId)) return;
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pinch && pointers.size >= 2) {
      const [a, b] = [...pointers.values()], r = stage.getBoundingClientRect();
      const next = clamp(pinch.k * (Math.hypot(a.x - b.x, a.y - b.y) / pinch.d), MIN_K, MAX_K);
      zoomAt(next / k, (a.x + b.x) / 2 - r.left, (a.y + b.y) / 2 - r.top);
    } else if (drag && inline) {
      if (e.pointerType !== "touch") stage.scrollLeft = drag.left - (e.clientX - drag.x);
    } else if (drag) {
      cx = drag.cx - (e.clientX - drag.x) / k;
      cy = drag.cy - (e.clientY - drag.y) / k;
      apply();
    }
  });
  const release = (e) => {
    pointers.delete(e.pointerId);
    if (pointers.size < 2) pinch = null;
    if (pointers.size === 1) { const [p] = [...pointers.values()]; drag = { x: p.x, y: p.y, cx, cy, left: stage.scrollLeft }; }
    if (!pointers.size) { drag = null; svg.classList.remove("is-panning"); }
  };
  svg.addEventListener("pointerup", release);
  svg.addEventListener("pointercancel", release);
  stage.addEventListener("wheel", (e) => {
    if (wheel === "ctrl" && !(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    const r = stage.getBoundingClientRect();
    zoomAt(Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0015)), e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });

  svg.addEventListener("click", (e) => {
    const g = e.target.closest?.(".mm-node");
    if (!g) return;
    const id = g.getAttribute("data-id");
    if (e.target.closest(".mm-knob")) { toggle(id); return; }
    if (e.target.closest(".mm-plus")) { hooks.plus?.(id); return; }
    if (e.target.closest(".mm-info")) { select(id); hooks.details?.(id); return; }
    if (id.endsWith(":more")) { state.all.add(id.replace(/:more$/, "")); redraw(); return; }
    hooks.click ? hooks.click(id, e) : select(id, { focus: true });
  });
  svg.addEventListener("dblclick", (e) => {
    const g = e.target.closest?.(".mm-node");
    if (g) hooks.double?.(g.getAttribute("data-id"));
  });

  const watch = typeof ResizeObserver === "function" ? new ResizeObserver(() => {
    if (inline) {
      if (overview) sizeInline();
      else if (stage.clientWidth !== lastWidth) firstBranch();
      lastWidth = stage.clientWidth;
      return;
    }
    const r = stage.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const first = !size.w;
    size = { w: r.width, h: r.height };
    if (first || !fitted) fit(); else apply();
  }) : null;
  watch?.observe(stage);

  redraw();
  return {
    el: stage, svg, state, minimap: minimap ? mini.el : null,
    redraw, fit, zoomAt, pan, centerOn, toggle, expandAll, collapseAll, select, focusNode, setFind, stepFind, reveal, toSvg, boxOf,
    zoom: (f) => zoomAt(f),
    original: () => { zoomAt(1 / k); if (inline) firstBranch(); },
    nodeEl: (id) => els.get(id)?.g || null,
    layoutOut: () => state.out,
    setMode(mode) { state.mode = mode; redraw(); fit(); },
    setEditing(on) { state.editing = on; for (const entry of els.values()) entry.sig = ""; redraw(); },
    // `keep`: the folds stay as they are (an edit or a save); else the first state of the tree is made again
    setTree(next, { keep = false } = {}) {
      state.tree = next;
      state.mode = next.layout || "auto";
      if (!keep) { state.open = M.defaultOpen(next); state.all = new Set(); state.selected = null; state.hits = []; state.now = -1; state.finding = false; }
      redraw();
      if (!keep) fit();
    },
    destroy() { watch?.disconnect(); },
  };
}

// --- exports (§11) ----------------------------------------------------------------------------------------------

const FORMATS = [["svg", "SVG로 내보내기"], ["png", "PNG로 내보내기"], ["pdf", "PDF로 내보내기"], ["pptx", "PPT 슬라이드로 내보내기"], ["md", "개요(Markdown)로 내보내기"]];

function theme() {
  const set = document.documentElement.getAttribute("data-theme");
  if (set === "light" || set === "dark") return set;
  return typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function saveBlob(blob, name) {
  const href = URL.createObjectURL(blob);
  const link = h("a", { href, download: name, hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

async function toPng(text, name) {
  const box = /viewBox="\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)\s*"/.exec(text);
  const w = box ? Number(box[1]) : 800, hh = box ? Number(box[2]) : 600;
  const bytes = new TextEncoder().encode(text);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  const img = new Image();
  await new Promise((ok, bad) => { img.onload = ok; img.onerror = () => bad(new Error("그림을 만들지 못했습니다")); img.src = `data:image/svg+xml;base64,${btoa(bin)}`; });
  const scale = Math.min(2, 8192 / Math.max(w, hh));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(w * scale));
  canvas.height = Math.max(1, Math.round(hh * scale));
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--lk-paper").trim() || "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((ok) => canvas.toBlob(ok, "image/png"));
  if (!blob) throw new Error("그림을 만들지 못했습니다");
  saveBlob(blob, name);
}

// from: {path, n} of a saved map or {source}; shown: "all" or the ids that are open.
export async function exportMap(app, from, format, { shown = "all", title = "마인드맵" } = {}) {
  const body = { ...(from.path ? { path: from.path, n: from.n || 0 } : { source: from.source }), format: format === "png" ? "svg" : format, theme: theme(), shown };
  let response;
  try {
    response = await fetch(`${app.base()}/mindmap/export`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    toast("서버에 연결하지 못했습니다");
    return false;
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    toast(data.error || `내보내지 못했습니다 (HTTP ${response.status})`, { ms: 8000 });
    return false;
  }
  const safe = title.replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").slice(0, 80) || "마인드맵";
  try {
    if (format === "png") { await toPng(await response.text(), `${safe}.png`); return true; }
    const named = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") || "");
    let file = `${safe}.${format}`;
    try { if (named) file = decodeURIComponent(named[1]); } catch { /* the name made here */ }
    saveBlob(await response.blob(), file);
    return true;
  } catch (error) {
    toast(error.message || String(error));
    return false;
  }
}

const exportItems = (app, from, title, shown = () => "all") => FORMATS.map(([format, label]) => ({ label, icon: "down",
  onSelect: () => { toast("내보내는 중입니다"); exportMap(app, from, format, { shown: shown(), title }); } }));

// --- the inline figure (§12.1) ----------------------------------------------------------------------------------

// opts: {path, n, live, chat: {cid, eid}, reload}
export function mindmapNode(app, source, opts = {}) {
  const tree = M.parseOutline(source);
  const figure = h("figure", { class: "mm-fig", "aria-label": tree ? `마인드맵: ${tree.title}` : "마인드맵" });
  if (!tree) {
    figure.append(h("p", { class: "mm-empty", role: "note" }, BAD), codeBlock(source, { lang: "mindmap" }));
    return figure;
  }
  const from = opts.path && !opts.live ? { path: opts.path, n: opts.n || 0 } : { source };
  const open = (node) => openMap(app, { source, path: opts.live ? null : opts.path, n: opts.n, chat: opts.chat, node, reload: opts.reload });
  const inline = !!(opts.chat || opts.path || opts.live);
  const view = createView(app, { tree, wheel: "ctrl", minimap: false, inline, hooks: {
    click: (id) => {
      view.select(id);
      const node = M.index(tree).get(id)?.node;
      if (node?.children.length) view.toggle(id); else open(id);
    },
    details: (id) => open(id),
  } });
  const code = codeBlock(source, { lang: "mindmap" });
  code.hidden = true;
  const small = (label, run, attrs) => btn(label, run, { kind: "quiet small", attrs });
  const more = btn("더 보기", (e) => openMenu(e.currentTarget, [
    ...exportItems(app, from, tree.title),
    "sep",
    { label: "코드 보기", icon: "code", onSelect: () => { code.hidden = !code.hidden; } },
    opts.chat && { label: "위키에 저장", icon: "doc", onSelect: () => jobs.saveSource(app, source, tree.title) },
  ].filter(Boolean)), { kind: "quiet small", menu: true, attrs: { "data-key": "mm-more" } });
  const bar = h("div", { class: "mm-bar", role: "toolbar", "aria-label": "마인드맵 도구", title: "확대: Ctrl+휠" },
    small("모두 펼치기", () => view.expandAll(), { "data-key": "mm-expand" }),
    small("모두 접기", () => view.collapseAll(), { "data-key": "mm-collapse" }),
    small("−", () => view.zoom(0.8), { "aria-label": "축소", "data-key": "mm-out" }),
    small("+", () => view.zoom(1.25), { "aria-label": "확대", "data-key": "mm-in" }),
    small("맞춤", () => view.fit(), { "data-key": "mm-fit" }),
    inline && small("100%", () => view.original(), { "aria-label": "원래 크기", "data-key": "mm-original" }),
    h("span", { class: "grow" }),
    small("크게 보기", () => open(null), { "data-key": "mm-large" }),
    more);
  figure.append(bar, view.el, code,
    h("figcaption", null, `마인드맵: ${tree.title} · 항목 ${num(M.count(tree))}개`));
  return figure;
}

// --- the large view (§12.2) -------------------------------------------------------------------------------------

// opts: {source?, path?, n?, chat?, node?, reload?}
export function openMap(app, opts = {}) {
  const m = { path: opts.path || null, n: opts.n || 0, sha: null, tree: null, saved: null, notices: [], editing: false, forceClose: false, changed: false,
    base: null, proposal: null, drawer: false, selected: null };
  const first = opts.source ? M.parseOutline(opts.source) : null;
  m.tree = first || { version: 1, title: "마인드맵", from: null, layout: "auto", removed: [], root: { id: "r", label: "마인드맵", summary: "", sources: [], edited: false, added: false, folded: false, children: [] } };
  m.saved = m.tree;
  const dirty = () => !!editor && editor.dirty();

  const bars = new Map();
  const notes = h("div", { class: "mm-notes" });
  const paintBars = () => notes.replaceChildren(...bars.values());
  const strip = (text, actions = [], cls = "") => h("div", { class: `mm-strip ${cls}`.trim(), role: cls === "warn" ? "alert" : "status" },
    h("span", { class: "grow" }, text),
    actions.map((a) => btn(a.label, a.run, { kind: `small${a.primary ? " primary" : ""}${a.danger ? " danger" : ""}` })));
  const setBar = (key, node) => { if (node) bars.set(key, node); else bars.delete(key); paintBars(); };
  const status = h("div", { class: "mm-status", role: "status" });
  const say = (text) => { status.textContent = text; };

  const view = createView(app, { tree: m.tree, wheel: "always", hooks: {
    select: (id) => { m.selected = id; paintDrawer(); },
    details: (id) => { view.select(id); showDrawer(true); },
    double: (id) => editor?.rename(id),
    plus: (id) => editor?.addChild(id),
    nodeDown: (e, id) => editor?.nodeDown(e, id),
    key: (e) => editor?.key(e) || false,
    fold: () => miniAuto(),
    view: () => {},
  } });
  const miniOff = () => view.minimap.hasAttribute("hidden");
  const miniHide = (on) => { if (on) view.minimap.setAttribute("hidden", ""); else view.minimap.removeAttribute("hidden"); };
  const miniAuto = () => { if (!pinMini) miniHide(view.layoutOut().nodes.length <= 60); };
  let pinMini = false;

  // --- the head ---
  const find = h("input", { type: "search", class: "input", placeholder: "가지 찾기", "aria-label": "가지 찾기", "data-key": "mm-find", autocomplete: "off" });
  const count = h("span", { class: "mm-count", role: "status" });
  const paintCount = (n) => {
    if (!find.value.trim()) { count.textContent = ""; return; }
    count.textContent = n ? `${view.state.now + 1} / ${n}` : "찾는 가지가 없습니다";
  };
  find.addEventListener("input", () => paintCount(view.setFind(find.value)));
  find.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter") { e.preventDefault(); paintCount(view.state.hits.length ? (view.stepFind(e.shiftKey ? -1 : 1), view.state.hits.length) : 0); }
    if (e.key === "Escape" && find.value) { e.preventDefault(); e.stopPropagation(); find.value = ""; paintCount(view.setFind("")); }
  });
  const small = (label, run, attrs, kind = "") => btn(label, run, { kind: `quiet small ${kind}`.trim(), attrs });
  const pressed = (button, on) => button.setAttribute("aria-pressed", String(!!on));
  const modeWords = [["auto", "자동"], ["right", "오른쪽으로"], ["both", "양쪽으로"]];
  const layoutButton = small("배치", (e) => openMenu(e.currentTarget, modeWords.map(([mode, word]) => ({ label: word, radio: true,
    checked: view.state.mode === mode, onSelect: () => { if (m.editing) editor.layout(mode); else view.setMode(mode); } }))), { "data-key": "mm-layout", "aria-haspopup": "menu" });
  const miniButton = small("미니맵", () => { pinMini = true; miniHide(!miniOff()); pressed(miniButton, !miniOff()); }, { "data-key": "mm-mini" });
  const editButton = small("편집", () => setEditing(!m.editing), { "data-key": "mm-edit" });
  const rebuildButton = small("다시 만들기", () => askRebuild(), { "data-key": "mm-rebuild" });
  const exportButton = small("내보내기", (e) => openMenu(e.currentTarget, [
    ...exportItems(app, from(), m.tree.title, () => (shownOnly ? [...view.state.open] : "all")),
    "sep", { label: "지금 보이는 가지만", check: true, checked: shownOnly, onSelect: () => { shownOnly = !shownOnly; } },
  ]), { "data-key": "mm-export", "aria-haspopup": "menu" });
  let shownOnly = false;
  const from = () => (m.path ? { path: m.path, n: m.n } : { source: opts.source || "" });
  const closeButton = small("닫기", () => { if (guard()) dialog.close(); }, { "data-key": "mm-close" });
  const undoButton = small("되돌리기", () => editor.undo(), { "data-key": "mm-undo" });
  const redoButton = small("다시 실행", () => editor.redo(), { "data-key": "mm-redo" });
  const saveButton = small("저장", () => saveNow(), { "data-key": "mm-save" }, "primary");
  const stateWord = h("span", { class: "mm-state", role: "status" });
  const editBar = h("span", { class: "mm-head", hidden: true }, undoButton, redoButton, saveButton, stateWord);
  const head = h("div", { class: "mm-head", role: "toolbar", "aria-label": "마인드맵 도구" },
    find, count,
    small("모두 펼치기", () => view.expandAll(), { "data-key": "mm-expand" }),
    small("모두 접기", () => view.collapseAll(), { "data-key": "mm-collapse" }),
    small("−", () => view.zoom(0.8), { "aria-label": "축소", "data-key": "mm-out" }),
    small("+", () => view.zoom(1.25), { "aria-label": "확대", "data-key": "mm-in" }),
    small("맞춤", () => view.fit(), { "data-key": "mm-fit" }),
    layoutButton, miniButton, editButton, rebuildButton, exportButton, closeButton, editBar);

  // --- the drawer (details of one node) ---
  const drawer = h("aside", { class: "mm-drawer", "aria-label": "가지 자세히", hidden: true });
  function showDrawer(on) { m.drawer = on; drawer.hidden = !on; paintDrawer(); }
  function paintDrawer() {
    if (!m.drawer) return;
    const id = m.selected || m.tree.root.id, at = M.index(view.state.tree).get(id);
    if (!at) { drawer.replaceChildren(); return; }
    const { node } = at, route = M.pathTo(view.state.tree, id).map((n) => n.label);
    const words = [node.edited && "사람이 고침", node.added && "AI가 추가", view.state.proposed.has(id) && "제안"].filter(Boolean);
    const sources = node.sources.length ? h("ul", null, node.sources.map((src) => {
      const label = jobs.sourceLabel(src);
      if (src.found === false) return h("li", { class: "mm-gone" }, `${label} (찾을 수 없음)`);
      return h("li", null, btn(label, () => { dialog.close(); jobs.openSource(app, src); }, { kind: "quiet small", attrs: { "data-key": `mm-src-${node.sources.indexOf(src)}` } }));
    })) : h("p", { class: "help" }, "근거가 적혀 있지 않습니다.");
    const write = m.editing && !view.state.proposed.size;
    const summary = write ? h("textarea", { class: "input", rows: "3", "aria-label": "설명", maxlength: String(M.MAX_SUMMARY), "data-key": "mm-summary" }) : null;
    if (summary) {
      summary.value = node.summary;
      summary.addEventListener("change", () => editor.describe(id, summary.value));
    }
    drawer.replaceChildren(...[
      h("h3", null, node.label),
      route.length > 1 && h("p", { class: "mm-path" }, route.map((l, i) => (i === 0 ? "중심" : l)).join(" › ")),
      summary || (node.summary && h("p", null, node.summary)),
      words.length > 0 && h("div", { class: "mm-words" }, words.map((w) => h("span", { class: "chip" }, w))),
      view.state.proposed.has(id) && h("label", { class: "row" }, h("input", { type: "checkbox", checked: !view.state.off.has(id), "data-key": "mm-keep",
        onchange: (e) => { if (e.target.checked) view.state.off.delete(id); else view.state.off.add(id); view.redraw(); } }), " 추가에 포함"),
      h("h4", null, "근거"), sources,
      h("div", { class: "mm-actions" },
        btn("이 주제로 질문하기", () => { dialog.close(); jobs.askAbout(app, { path: m.path, n: m.n, node: id, route: route.slice(1).length ? route.slice(1) : route, chat: opts.chat }); }, { kind: "small", attrs: { "data-key": "mm-ask" } }),
        btn("이 가지를 노트로", () => jobs.nodeToNote(app, { path: m.path, n: m.n, source: opts.source, node: id, title: node.label }), { kind: "small", attrs: { "data-key": "mm-note" } }),
        m.path && !m.editing && btn("이 노드 더 자세히", () => expand(id), { kind: "small", attrs: { "data-key": "mm-expand-node" } }),
        write && id !== m.tree.root.id && btn("지우기", () => editor.remove(id), { kind: "small danger", attrs: { "data-key": "mm-remove" } }))]
      .filter((c) => c !== null && c !== undefined && c !== false && c !== ""));  // replaceChildren would write `false` as text
  }

  // --- the body ---
  const main = h("div", { class: "mm-main" }, view.el, drawer);
  view.el.append(view.minimap);
  miniHide(true);
  const dialog = openDialog({ title: `마인드맵: ${m.tree.title}`, cls: "mm-dialog", guard: () => guard(),
    body: [head, notes, main, status],
    onClose: () => { unsubscribe(); view.destroy(); if (m.changed) opts.reload?.(); } });
  const setTitle = () => {
    const word = dialog.form.querySelector("#dlg-title");
    if (word) word.textContent = `마인드맵: ${view.state.tree.title}`;
  };

  function guard() {
    if (m.forceClose || !dirty()) return true;
    setBar("close", strip("저장하지 않은 변경이 있습니다. 닫을까요?", [
      { label: "닫기", danger: true, run: () => { m.forceClose = true; dialog.close(); } },
      { label: "계속 편집", run: () => setBar("close", null) }], "warn"));
    return false;
  }

  // Esc: the drawer first, then the dialog
  dialog.form.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const mod = e.ctrlKey || e.metaKey;
    if (e.key === "Escape" && m.drawer && !e.target.closest?.(".mm-rename")) { e.preventDefault(); showDrawer(false); return; }
    if ((e.key === "/" && !e.target.closest?.("input, textarea")) || (mod && (e.key === "f" || e.key === "F"))) { e.preventDefault(); find.focus(); find.select(); return; }
    if (mod && (e.key === "s" || e.key === "S") && m.editing) { e.preventDefault(); saveNow(); }
  });

  // --- editing ---
  let editor = null;
  const env = {
    view, say, tree: () => view.state.tree,
    apply(next, words, select) {
      view.setTree(next, { keep: true });
      m.tree = next;
      if (select) view.select(select, { focus: true }); else paintDrawer();
      if (words) say(words);
      paintEdit();
      setTitle();
    },
    ask: (text, actions) => setBar("edit", text ? strip(text, actions, "warn") : null),
    drawer: (id) => { view.select(id); showDrawer(true); },
  };
  function paintEdit() {
    editBar.hidden = !m.editing;
    editButton.setAttribute("aria-pressed", String(m.editing));
    if (!m.editing) return;
    undoButton.disabled = !editor.canUndo();
    redoButton.disabled = !editor.canRedo();
    stateWord.textContent = dirty() ? "저장 안 됨" : "저장됨";
    saveButton.disabled = !dirty();
  }
  function setEditing(on) {
    if (on && (!m.path || view.state.proposed.size)) return;
    if (!on && !guardLeave()) return;
    m.editing = on;
    if (on) { editor = createEditor(env, m.tree); }
    else { editor?.leave(); editor = null; }
    view.setEditing(on);
    if (!on) view.setTree(m.tree, { keep: true });
    paintEdit();
    paintDrawer();
    if (on) say("편집 중입니다. 가지를 고르고 F2로 이름을 바꾸고, Tab과 Enter로 가지를 더합니다.");
  }
  function guardLeave() {
    if (!dirty()) return true;
    toast("먼저 저장하세요.");
    return false;
  }
  async function saveNow() {
    if (!m.editing || !dirty()) return;
    try {
      const got = await app.api(`${app.base()}/mindmap/note`, "PUT", { path: m.path, n: m.n, sha: m.sha, tree: M.forSave(view.state.tree) });
      m.sha = got.sha;
      m.tree = carry(view.state.tree, got.tree);
      m.changed = true;
      editor.reset(m.tree);
      view.setTree(m.tree, { keep: true });
      setBar("conflict", null);
      toast("마인드맵을 저장했습니다");
      paintEdit();
      paintDrawer();
    } catch (error) {
      if (error.status === 409 || error.code === "conflict") {
        setBar("conflict", strip("그 사이 문서가 바뀌었습니다.", [{ label: "다시 불러오기", run: () => reloadAsk() }], "warn"));
      } else toast(error.message || String(error), { ms: 8000 });
    }
  }
  function reloadAsk() {
    setBar("conflict", strip("다시 불러오면 이 창에서 고친 내용이 사라집니다. 불러올까요?", [
      { label: "다시 불러오기", danger: true, run: async () => { setBar("conflict", null); await load(); } },
      { label: "취소", run: () => setBar("conflict", null) }], "warn"));
  }
  // the titles and the found flags of the sources are read-only: carried over to the tree the server gave back
  function carry(old, next) {
    const known = new Map();
    for (const [node] of M.walk(old)) for (const src of node.sources) if (src.title !== undefined) known.set(JSON.stringify([src.kind, src.path, src.cid, src.source]), src);
    for (const [node] of M.walk(next)) node.sources = node.sources.map((src) => { const had = known.get(JSON.stringify([src.kind, src.path, src.cid, src.source])); return had ? { ...src, title: had.title, found: had.found } : src; });
    return next;
  }

  // --- the jobs of this map: rebuild, expand ---
  let unsubscribe = () => {};
  function askRebuild() {
    if (dirty()) { toast("먼저 저장하세요."); return; }
    setBar("rebuild", strip("같은 자료에서 가지를 다시 뽑습니다. 끝나면 합칠지 바꿀지 고릅니다.", [
      { label: "다시 만들기", primary: true, run: async () => {
        setBar("rebuild", null);
        try { await jobs.startRebuild(app, { path: m.path, n: m.n, sha: m.sha }); } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
      } },
      { label: "취소", run: () => setBar("rebuild", null) }]));
  }
  async function expand(id) {
    if (dirty()) { toast("먼저 저장하세요."); return; }
    try { await jobs.startExpand(app, { path: m.path, n: m.n, sha: m.sha }, id); } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
  }
  const sameMap = (job) => job.target && job.target.path === m.path && (job.target.n || 0) === m.n;
  async function receive(job) {
    if (!job?.proposal || !m.path || !sameMap(job)) return;
    if (job.kind === "expand") await showExpand(job);
    else if (job.kind === "rebuild") showRebuild(job);
  }
  function showRebuild(job) {
    setBar("proposal", strip("다시 만든 마인드맵이 준비되었습니다.", [{ label: "확인하기", primary: true, run: () => sheet(job) }]));
  }
  async function showExpand(job) {
    let got;
    try { got = await jobs.jobTree(app, job.id); } catch (error) { toast(error.message || String(error)); return; }
    if (!got?.tree) return;
    const known = new Set([...M.walk(m.tree)].map(([n]) => n.id));
    const fresh = [...M.walk(got.tree)].map(([n]) => n.id).filter((id) => !known.has(id));
    if (!fresh.length) return;
    if (m.editing) setEditing(false);
    m.base = m.tree;
    view.state.proposed = new Set(fresh);
    view.state.off = new Set();
    for (const id of fresh) view.state.open.add(M.index(got.tree).get(id)?.parent?.id);
    view.setTree(got.tree, { keep: true });
    editButton.disabled = true;
    setBar("proposal", strip(`AI가 하위 가지 ${num(fresh.length)}개를 제안했습니다`, [
      { label: "추가", primary: true, run: async () => {
        const keep = fresh.filter((id) => !view.state.off.has(id));
        try { await jobs.apply(app, job.id, { sha: m.sha, keep }); await endProposal(); } catch (error) { toast(error.message || String(error), { ms: 8000 }); await endProposal(); }
      } },
      { label: "버리기", run: async () => { await jobs.discard(app, job.id).catch(() => {}); await endProposal(); } }]));
  }
  async function endProposal() {
    view.state.proposed = new Set();
    view.state.off = new Set();
    editButton.disabled = false;
    setBar("proposal", null);
    m.changed = true;
    await load();
  }
  function sheet(job) {
    const c = job.counts || { kept: 0, added: 0, removed: 0 };
    const close = () => layer.remove();
    const choice = (word, primary, text, run) => h("button", { type: "button", class: `btn ${primary ? "primary" : ""} mm-choice`.trim(), onclick: run },
      h("span", null, word), h("small", null, text));
    const apply = (mode) => async () => {
      try { await jobs.apply(app, job.id, { mode, sha: m.sha }); close(); m.changed = true; setBar("proposal", null); await load(); toast("마인드맵을 저장했습니다"); }
      catch (error) { close(); toast(error.message || String(error), { ms: 8000 }); if (error.status === 409) await load(); }
    };
    const layer = h("div", { class: "mm-sheet" }, h("div", { role: "dialog", "aria-label": "다시 만든 마인드맵" },
      h("h3", null, "다시 만든 마인드맵"),
      choice("합치기", true, `고친 가지 ${num(c.kept)}개는 그대로 두고, 새 가지 ${num(c.added)}개를 더하고, 없어진 가지 ${num(c.removed)}개를 뺍니다.`, apply("merge")),
      choice("바꾸기", false, `지금 지도를 새 지도로 바꿉니다. 고친 가지 ${num(c.kept)}개도 사라집니다. 이전 지도는 노트의 이전 버전에 남습니다.`, apply("replace")),
      choice("버리기", false, "새 지도를 쓰지 않습니다.", async () => { close(); await jobs.discard(app, job.id).catch(() => {}); setBar("proposal", null); })));
    main.append(layer);
    layer.querySelector("button")?.focus();
  }

  // --- loading ---
  async function load() {
    if (!m.path) { paintAll(); return; }
    let got;
    try {
      got = await app.api(`${app.base()}/mindmap/note?${new URLSearchParams({ path: m.path, n: String(m.n) })}`);
    } catch (error) {
      toast(error.message || String(error), { ms: 6000 });
      m.path = null;
      paintAll();
      return;
    }
    m.sha = got.sha;
    m.tree = got.tree;
    m.saved = got.tree;
    m.notices = got.notices || [];
    if (editor) { editor.reset(m.tree); }
    view.setTree(m.tree, { keep: !!editor || m.keepFolds });
    m.keepFolds = true;
    paintAll();
  }
  function paintAll() {
    const seen = new Set();
    const lines = (m.notices || []).filter((n) => !seen.has(n.text) && seen.add(n.text));
    setBar("notices", lines.length ? h("div", { class: "mm-strip", role: "status" }, h("span", { class: "grow" }, lines.map((n) => n.text).join(" "))) : null);
    editButton.hidden = !m.path;
    rebuildButton.hidden = !(m.path && m.tree.from);
    setTitle();
    paintDrawer();
    paintEdit();
    miniAuto();
    pressed(miniButton, !miniOff());
  }
  paintAll();
  unsubscribe = jobs.subscribe((job) => receive(job));
  load().then(async () => {
    if (opts.node && view.state.out) { view.reveal(opts.node); view.select(opts.node); showDrawer(true); }
    if (!m.path) return;
    const waiting = await jobs.waiting(app, m.path, m.n).catch(() => null);
    if (waiting) await receive(waiting);
  });
  if (opts.node) { view.reveal(opts.node); view.select(opts.node); showDrawer(true); }
  return { close: () => dialog.close(), view };
}
