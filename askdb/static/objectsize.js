// Display dimensions only. The grips live outside editable DOM, so neither copy nor
// saving a note can include the controls. A single set serves every visible page.
import { h, btn } from "./ui.js";

const READER = ".wk-read-body,.wk-stage,.wk-preview,.entry,.nc-turn";
const SKIP = "dialog,.slide,.dc-card,.composer,.wk-imgcard,.imged-port,.answer-original,.wk-mdx-source";
const TARGETS = [
  ["table", ".tablewrap,.ch-tablewrap"],
  ["diagram", ".wk-diagram-view"],
  ["chart", ".chart>.ch-svg"],
  ["map", ".mm-fig .mm-flow"],
  ["svg", ".wk-svg-box,.preview-vector"],
  ["picture", ".wk-read-body img.wk-img,.show-frame>.show-img,.relpic-inline img.rp-img"],
];
const OBJECT = TARGETS.map(([, sel]) => sel).join(",");
const AXES = { e: "너비", s: "높이", se: "너비와 높이" };
const clamp = (n, low, high) => Math.round(Math.min(high, Math.max(low, n)));
const px = (el, name, n) => el.style.setProperty("--os-" + name, n + "px");

// Keys contain only a short opaque identifier. Never save paths, questions or cell values.
function idFor(text) {
  let n = 2166136261;
  for (let i = 0; i < text.length; i++) n = Math.imul(n ^ text.charCodeAt(i), 16777619);
  return (n >>> 0).toString(36);
}
function apply(el, w, h) {
  el.classList.toggle("os-width", !!w);
  el.classList.toggle("os-height", !!h);
  const card = el.parentElement;
  if (el.matches(".tablewrap") && card?.matches(".tablecard")) {
    card.classList.toggle("os-card", !!w);
    px(card, "card", w);
  }
  px(el, "width", w);
  px(el, "height", h);
}

export function init(app) {
  const installed = new WeakMap();
  const prefs = () => {
    const rows = app.pref("displaySizes");
    return new Map((Array.isArray(rows) ? rows : []).filter(r => Array.isArray(r) &&
      typeof r[0] === "string" && /^[a-z0-9]{1,8}$/.test(r[0]) && Array.isArray(r[1]) &&
      (r[1].length === 2 || r[1].length === 3) && r[1].slice(0, 2).every(v => Number.isInteger(v) && v >= 0 && v <= 65536)));
  };
  let current = null, drag = null, pending = 0;
  const host = el => el.closest(".tablecard") || el;

  // Collect just the changed branches. No per-cell observers, no text indexing and no
  // layout reads while rendering long conversations.
  function bind(root) {
    const items = [...root.querySelectorAll(OBJECT)];
    if (root.matches(OBJECT)) items.unshift(root);
    if (!items.length) return;
    const saved = prefs(), groups = new Map();
    for (const el of items) {
      if (installed.has(el) || el.closest(SKIP)) continue;
      const reader = el.closest(READER);
      if (!reader || !reader.closest(".thread,.nc-thread,.wk-scroll,.wk-stage,.wk-preview,.wk-read-body")) continue;
      const [kind, sel] = TARGETS.find(([, selector]) => el.matches(selector));
      if (kind === "table" && !el.querySelector("table")) continue;
      const scope = reader.dataset.displayId || location.hash.split("?")[0];
      if (!groups.has(reader)) groups.set(reader, new Map());
      const group = groups.get(reader);
      if (!group.has(kind)) group.set(kind, new Map([...reader.querySelectorAll(sel)].map((node, i) => [node, i])));
      const index = group.get(kind).get(el);
      const key = idFor([app.state.id, scope, kind, index].join("\n"));
      const [w, h, savedCells] = saved.get(key) || [0, 0];
      const cells = cleanCells(savedCells);
      installed.set(el, { el, key, w, h, cells });
      if (w || h) apply(el, w, h);
      const parent = host(el);
      if (!el.hasAttribute("tabindex") && !el.isContentEditable && !el.closest("button,a")) el.tabIndex = 0;
      if (el.tabIndex >= 0) el.setAttribute("aria-keyshortcuts", "Alt+F10");
      parent.dataset.displayKey = key;
      if (kind === "table") parent.dispatchEvent(new CustomEvent("displayready", { bubbles: true, detail: { key, cells } }));
    }
  }
  const handles = Object.entries(AXES).map(([axis, name]) => h("button", {
    type: "button", class: "os-handle", "data-axis": axis, "aria-label": name + " 조절",
    title: name + " 조절 · 방향키로 조절 · 두 번 눌러 복원",
  }));
  const restore = btn("기본 크기", reset, { kind: "os-reset small", attrs: { title: "표시 크기 초기화" } });
  const value = h("span", { class: "os-size", role: "status" });
  const outline = h("div", { class: "os-outline", hidden: true, role: "group", "aria-label": "크기 조절" },
    handles, restore, value);
  document.body.append(outline);

  function cleanCells(value) {
    return Array.isArray(value) ? value.filter(r => Array.isArray(r) && r.length === 3 &&
      (r[0] === 0 || r[0] === 1) && r.every(n => Number.isInteger(n) && n >= 0 && n <= 65536)).slice(-16) : [];
  }
  function keep(item = current) {
    const { key, w, h, cells } = item;
    const sizes = prefs();
    sizes.delete(key);
    if (w || h || cells.length) sizes.set(key, [w, h, cells]);
    const recent = [...sizes].slice(-48);
    while (JSON.stringify(recent).length > 2048) recent.shift();
    app.setPref("displaySizes", recent);
  }
  function reset() {
    if (!current) return;
    current.w = current.h = 0;
    current.cells = [];
    apply(current.el, 0, 0);
    host(current.el).dispatchEvent(new CustomEvent("displayreset", { bubbles: true }));
    keep();
    schedule();
  }
  function position() {
    pending = 0;
    if (!current) return;
    const el = current.el;
    if (!el.isConnected || !el.offsetWidth && !el.getBoundingClientRect().width) { choose(null); return; }
    const box = el.getBoundingClientRect();
    const clip = el.closest(".wk-scroll,.wk-stage,.wk-preview,.thread,.nc-thread")?.getBoundingClientRect();
    if (!drag && (box.bottom < (clip?.top ?? 0) || box.top > (clip?.bottom ?? innerHeight))) {
      choose(null);
      return;
    }
    px(outline, "x", box.left);
    px(outline, "y", box.top);
    px(outline, "w", box.width);
    px(outline, "h", box.height);
    const top = Math.max(0, (clip?.top ?? 0) - box.top);
    const bottom = Math.min(box.height, (clip?.bottom ?? innerHeight) - box.top);
    px(outline, "middle", (top + bottom) / 2);
    const above = box.top - (clip?.top || 0) >= 40;
    px(outline, "tools", above ? -31 : top + 5);
    px(outline, "above", above ? -40 : (top > 0 ? top : -16));
    outline.classList.toggle("os-inside", !above);
    px(outline, "below", bottom < box.height ? box.height - bottom : -16);
    outline.classList.toggle("os-short", bottom - top < 54);
    restore.hidden = !!drag || !(current.w || current.h || current.cells.length);
    value.hidden = !drag;
    if (drag) value.textContent = Math.round(box.width / drag.scale) + " × " + Math.round(box.height / drag.scale);
  }
  function schedule() {
    if (current && !pending) pending = requestAnimationFrame(position);
  }
  const watch = new ResizeObserver(schedule);
  function choose(next) {
    if (drag || current === next) return;
    watch.disconnect();
    current = next;
    outline.hidden = !next;
    if (next) {
      outline.classList.toggle("os-table", next.el.matches(".tablewrap,.ch-tablewrap"));
      watch.observe(next.el);
      schedule();
    }
  }
  function identify(e) {
    if (drag || outline.contains(e.target) || e.target.closest?.(".tq-col-edge,.tq-row-edge")) return;
    const el = e.target.closest?.(OBJECT);
    choose(el && installed.get(el) || null);
  }
  function dimensions() {
    const el = current.el, box = el.getBoundingClientRect();
    const scale = box.width / (el.offsetWidth || el.clientWidth) || 1;
    return { scale, w: Math.round(box.width / scale), h: Math.round(box.height / scale),
      max: Math.max(88, el.parentElement.matches(".os-card")
        ? el.parentElement.parentElement.clientWidth : el.parentElement.clientWidth) };
  }
  function size(axis, base, dx, dy) {
    if (axis.includes("e")) current.w = clamp(base.w + dx / base.scale, 88, base.max);
    if (axis.includes("s")) current.h = clamp(base.h + dy / base.scale, 56, 65536);
    apply(current.el, current.w, current.h);
    schedule();
  }
  function finish(cancel) {
    if (!drag) return;
    const { handle, id, old } = drag;
    drag = null;
    if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
    document.documentElement.classList.remove("os-sizing");
    if (cancel) {
      Object.assign(current, old);
      apply(current.el, current.w, current.h);
    } else if (current.el.isConnected) keep();
    schedule();
  }
  for (const handle of handles) {
    const axis = handle.dataset.axis;
    handle.addEventListener("pointerdown", e => {
      if (!current || drag || e.button !== 0 || !e.isPrimary) return;
      e.preventDefault();
      e.stopPropagation();
      handle.setPointerCapture(e.pointerId);
      const { w, h } = current;
      drag = { handle, id: e.pointerId, x: e.clientX, y: e.clientY, ...dimensions(), old: { w, h } };
      document.documentElement.classList.add("os-sizing");
      schedule();
    });
    handle.addEventListener("pointermove", e => {
      if (drag?.id === e.pointerId) size(axis, drag, e.clientX - drag.x, e.clientY - drag.y);
    });
    handle.addEventListener("pointerup", e => { if (drag?.id === e.pointerId) finish(false); });
    for (const event of ["lostpointercapture", "pointercancel"]) {
      handle.addEventListener(event, e => { if (drag?.id === e.pointerId) finish(true); });
    }
    handle.addEventListener("dblclick", reset);
    handle.addEventListener("keydown", e => {
      if (!current || e.altKey || e.ctrlKey || e.metaKey || e.isComposing) return;
      if (["Home", "Delete", "Backspace"].includes(e.key)) { e.preventDefault(); reset(); return; }
      const dx = { ArrowLeft: -1, ArrowRight: 1 }[e.key] || 0;
      const dy = { ArrowUp: -1, ArrowDown: 1 }[e.key] || 0;
      if (!dx && !dy) return;
      e.preventDefault();
      e.stopPropagation();
      const base = dimensions(), step = (e.shiftKey ? 1 : 8) * base.scale;
      size(axis, base, dx * step, dy * step);
      keep();
    });
  }

  document.addEventListener("keydown", e => {
    if (e.altKey && e.key === "F10" && current?.el.contains(e.target) && !drag && !e.isComposing) {
      e.preventDefault();
      handles[0].focus({ preventScroll: true });
    } else if (e.key === "Escape" && (drag || outline.contains(e.target))) {
      e.preventDefault();
      e.stopPropagation();
      if (drag) finish(true);
      else {
        const el = current?.el;
        el?.focus({ preventScroll: true });
        choose(null);
      }
    }
  }, true);
  document.addEventListener("displaychange", e => {
    const item = installed.get(e.target.closest(".tablewrap,.ch-tablewrap"));
    if (!item) return;
    item.cells = cleanCells(e.detail?.cells);
    keep(item);
    schedule();
  });
  document.addEventListener("pointerover", identify, true);
  document.addEventListener("focusin", identify, true);
  document.addEventListener("pointerdown", identify, true);
  window.addEventListener("scroll", schedule, true);
  window.addEventListener("resize", schedule);
  window.addEventListener("blur", () => { finish(true); choose(null); });
  new MutationObserver(changes => {
    for (const change of changes) {
      for (const node of change.addedNodes) {
        if (!(node instanceof Element) || !node.isConnected || outline.contains(node)) continue;
        if (node.matches("th,td,tr,thead,tbody,button,option,path,line,rect,text,tspan,span.icon,.tq-col-edge,.tq-row-edge,.os-outline")) continue;
        bind(node.matches("table") ? node.parentElement : node);
      }
    }
    if (current && !current.el.isConnected) { finish(true); choose(null); }
  }).observe(document.body, { childList: true, subtree: true });
  bind(document.body);
}
