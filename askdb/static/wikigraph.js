// The link graph (design wiki more §3.2): own SVG drawing, this note's neighbourhood or the whole wiki.
import { h, btn, openDialog, toast, num } from "./ui.js";
import { radial, force } from "./wikigraphlayout.js";

const SVG = "http://www.w3.org/2000/svg";
const s = (tag, attrs, ...children) => {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, String(value));
  node.append(...children);
  return node;
};
const KINDS = { term: "용어", rule: "규칙", topic: "주제", source: "자료 개요", note: "노트", missing: "없는 노트" };
const EMPTY = "아직 노트 사이에 링크가 없습니다. 글에 [[노트 이름]]을 쓰면 여기에 나타납니다.";
const R = 9;

export function openGraph(app, { path = null, open }) {
  const state = { local: !!path, depth: 1, missing: false, list: false, find: "", off: new Set(), data: null };
  let view = null, fit = null, turn = 0;
  const stage = h("div", { class: "wg-stage" });
  const note = h("p", { class: "help", role: "status" });
  const chips = h("div", { class: "wg-chips", role: "group", "aria-label": "보일 것" });
  const orphans = h("div", { class: "wg-orphans", hidden: true });
  const pick = (label, pressed, run, key) => h("button", { type: "button", class: "chip edge wg-chip",
    "aria-pressed": String(pressed), "data-key": key, onclick: run }, label);
  const choose = (node) => {
    if (node.missing) return;
    dialog.close();
    open(node.id);
  };

  const visibleData = () => {
    const nodes = state.data.nodes.filter((n) => !state.off.has(`k:${n.kind}`) && !state.off.has(`f:${n.folder}`));
    const ids = new Set(nodes.map((n) => n.id));
    return { nodes, edges: state.data.edges.filter((e) => ids.has(e.from) && ids.has(e.to)) };
  };
  const matches = (n) => !!state.find && n.title.toLocaleLowerCase().includes(state.find.toLocaleLowerCase());

  function setView(next) {
    view = next;
    stage.querySelector("svg")?.setAttribute("viewBox", `${view.x} ${view.y} ${view.w} ${view.h}`);
  }
  const zoom = (factor) => {
    if (!view) return;
    const w = Math.min(fit.w * 4, Math.max(120, view.w * factor)), ratio = w / view.w;
    setView({ x: view.x + (view.w - w) / 2, y: view.y + (view.h - view.h * ratio) / 2, w, h: view.h * ratio });
  };

  function draw() {
    const { nodes, edges } = visibleData();
    if (!nodes.length) { stage.replaceChildren(h("p", { class: "help" }, EMPTY)); view = null; return; }
    const at = state.local ? radial(nodes, edges) : force(nodes, edges);
    const xs = [...at.values()].map((p) => p.x), ys = [...at.values()].map((p) => p.y);
    const left = Math.min(...xs) - 90, top = Math.min(...ys) - 40;
    fit = { x: left, y: top, w: Math.max(Math.max(...xs) + 90 - left, 480), h: Math.max(Math.max(...ys) + 50 - top, 300) };
    fit.x = (Math.min(...xs) + Math.max(...xs)) / 2 - fit.w / 2;
    fit.y = (Math.min(...ys) + Math.max(...ys)) / 2 - fit.h / 2;
    const both = new Set(edges.map((e) => `${e.from}\n${e.to}`));
    const lines = [], head = (a, b) => {
      const d = Math.hypot(b.x - a.x, b.y - a.y) || 1, ux = (b.x - a.x) / d, uy = (b.y - a.y) / d;
      const tx = b.x - ux * (R + 2), ty = b.y - uy * (R + 2);
      return s("polygon", { class: "wg-head", points: `${tx},${ty} ${tx - ux * 8 - uy * 4},${ty - uy * 8 + ux * 4} ${tx - ux * 8 + uy * 4},${ty - uy * 8 - ux * 4}` });
    };
    for (const e of edges) {
      const a = at.get(e.from), b = at.get(e.to), back = both.has(`${e.to}\n${e.from}`);
      if (back && e.from > e.to) continue;  // one line for the pair, two heads
      const g = s("g", { class: "wg-edge", "data-a": e.from, "data-b": e.to },
        s("line", { x1: a.x, y1: a.y, x2: b.x, y2: b.y }), head(a, b));
      if (back) g.append(head(b, a));
      lines.push(g);
    }
    const marks = nodes.map((n) => {
      const p = at.get(n.id);
      const g = s("g", { class: `wg-node k-${n.kind}${n.level === 0 ? " is-center" : ""}${matches(n) ? " is-match" : ""}`,
        transform: `translate(${p.x} ${p.y})`, tabindex: "0", role: "button", "data-id": n.id,
        "aria-label": n.missing ? `${n.title}, 없는 노트` : `${n.title}, 링크 ${n.links_in + n.links_out}개` },
      s("circle", { r: n.level === 0 ? R + 4 : R }),
      s("text", { y: R + 16, "text-anchor": "middle" }, n.title.length > 18 ? `${n.title.slice(0, 17)}…` : n.title),
      s("title", {}, n.title));
      g.addEventListener("click", () => { if (!moved) choose(n); });
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(n); } });
      for (const [on, off] of [["pointerenter", "pointerleave"], ["focus", "blur"]]) {
        g.addEventListener(on, () => light(n.id));
        g.addEventListener(off, () => light(null));
      }
      return g;
    });
    const svg = s("svg", { class: "wg-svg", role: "group", "aria-label": "링크 그래프" }, ...lines, ...marks);
    let from = null, moved = false;
    svg.addEventListener("pointerdown", (e) => { moved = false; from = { x: e.clientX, y: e.clientY, view }; });
    svg.addEventListener("pointermove", (e) => {
      if (!from || !e.buttons) return;
      const dx = e.clientX - from.x, dy = e.clientY - from.y;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      if (!moved) svg.setPointerCapture(e.pointerId);
      moved = true;
      const scale = Math.max(view.w / svg.clientWidth, view.h / svg.clientHeight);
      setView({ ...view, x: from.view.x - dx * scale, y: from.view.y - dy * scale });
    });
    svg.addEventListener("pointerup", () => { from = null; });
    svg.addEventListener("wheel", (e) => { e.preventDefault(); zoom(e.deltaY > 0 ? 1.15 : 1 / 1.15); }, { passive: false });
    stage.replaceChildren(svg);
    setView({ ...fit });

    function light(id) {
      const near = new Set([id]);
      for (const e of edges) { if (e.from === id) near.add(e.to); if (e.to === id) near.add(e.from); }
      for (const g of marks) g.classList.toggle("dim", !!id && !near.has(g.getAttribute("data-id")));
      for (const g of lines) g.classList.toggle("dim", !!id && g.getAttribute("data-a") !== id && g.getAttribute("data-b") !== id);
    }
  }

  function table() {
    const { nodes } = visibleData();
    stage.replaceChildren(nodes.length ? h("table", { class: "wg-table" },
      h("thead", null, h("tr", null, ["노트", "나가는 링크", "들어오는 링크"].map((w) => h("th", { scope: "col" }, w)))),
      h("tbody", null, nodes.map((n) => h("tr", { class: matches(n) ? "is-match" : null },
        h("td", null, n.missing ? `${n.title} (없는 노트)` : h("button", { type: "button", class: "wk-blbtn", onclick: () => choose(n) }, n.title)),
        h("td", null, num(n.links_out)), h("td", null, num(n.links_in))))))
      : h("p", { class: "help" }, EMPTY));
  }

  function paint() {
    const d = state.data;
    if (!d) return;
    const kinds = [...new Set(d.nodes.map((n) => n.kind))];
    const folders = [...new Set(d.nodes.map((n) => n.folder))].filter((f) => f && !["terms", "rules", "topics", "sources"].includes(f));
    const toggle = (key) => () => { if (state.off.has(key)) state.off.delete(key); else state.off.add(key); paint(); };
    chips.replaceChildren(
      ...(kinds.length > 1 ? kinds.map((k) => pick(KINDS[k] || k, !state.off.has(`k:${k}`), toggle(`k:${k}`), `wg-k-${k}`)) : []),
      ...folders.map((f) => pick(f, !state.off.has(`f:${f}`), toggle(`f:${f}`), `wg-f-${f}`)));
    tabs();
    note.textContent = d.cut ? "노트가 많아 연결이 많은 400개만 그렸습니다."
      : !d.edges.length ? EMPTY : `노트 ${num(d.nodes.length)}개 · 링크 ${num(d.edges.length)}개`;
    lonely.textContent = `고립된 노트 ${num(d.orphan_count)}`;
    orphans.replaceChildren(h("ul", { class: "wt-tlist" }, d.orphans.map((o) => h("li", null,
      h("button", { type: "button", class: "wk-blbtn", onclick: () => choose(o) }, o.title)))));
    if (state.list) table(); else draw();
  }

  async function load() {
    const mine = ++turn;
    const q = new URLSearchParams();
    if (state.local) { q.set("path", path); q.set("depth", state.depth); }
    if (state.missing) q.set("missing", "1");
    try {
      const data = await app.api(`${app.base()}/wiki/graph?${q}`);
      if (mine !== turn) return;
      state.data = data;
      paint();
    } catch (error) { toast(error.message || String(error)); }
  }

  const head = h("div", { class: "wg-bar" });
  function tabs() {
    const set = (change) => () => { Object.assign(state, change); load(); tabs(); };
    head.replaceChildren(
      path ? h("div", { class: "wg-tabs", role: "group", "aria-label": "범위" },
        pick("이 노트 주변", state.local, set({ local: true }), "wg-local"),
        pick("전체", !state.local, set({ local: false }), "wg-all")) : "",
      state.local ? h("div", { class: "wg-tabs", role: "group", "aria-label": "단계" },
        pick("1단계", state.depth === 1, set({ depth: 1 }), "wg-d1"), pick("2단계", state.depth === 2, set({ depth: 2 }), "wg-d2")) : "",
      pick("없는 노트 보이기", state.missing, set({ missing: !state.missing }), "wg-missing"),
      pick("목록으로 보기", state.list, () => { state.list = !state.list; tabs(); paint(); }, "wg-list"),
      find,
      btn("−", () => zoom(1.25), { kind: "small", attrs: { "aria-label": "축소", "data-key": "wg-out" } }),
      btn("+", () => zoom(0.8), { kind: "small", attrs: { "aria-label": "확대", "data-key": "wg-in" } }),
      btn("맞춤", () => fit && setView({ ...fit }), { kind: "small", attrs: { "data-key": "wg-fit" } }),
      lonely);
  }
  const find = h("input", { type: "search", class: "input wg-find", placeholder: "노트 찾기", "aria-label": "그래프에서 찾기",
    "data-key": "wg-find", oninput: (e) => { state.find = e.target.value.trim(); if (state.list) table(); else {
      for (const g of stage.querySelectorAll(".wg-node")) {
        const n = state.data.nodes.find((x) => x.id === g.getAttribute("data-id"));
        g.classList.toggle("is-match", !!n && matches(n));
      } } } });
  const lonely = btn("고립된 노트 0", () => { orphans.hidden = !orphans.hidden; }, { kind: "small", attrs: { "data-key": "wg-orphans" } });
  tabs();
  const dialog = openDialog({ title: "링크 그래프", wide: true, cls: "wg-dlg",
    body: [head, chips, note, orphans, stage], footer: [btn("닫기", () => dialog.close())] });
  load();
}
