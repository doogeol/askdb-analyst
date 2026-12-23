// ```wave fences in the app (design-wave §9): the server draws the picture (askdb/wave_svg.py, the same drawing the
// share files, reports and slides carry) and it is shown as an <img>, which runs nothing and loads nothing. Over it
// a transparent layer reads the figure: hover shows a cursor and a readout line, a click pins A and then B (Δt, ΔV),
// the keyboard does the same (←/→, Shift, Home/End, Enter/Space, Escape). All positions are CSS custom properties
// set through the CSSOM; the words are textContent. The `readout` JSON of the reply says where lanes and rows are.
import { h, btn, codeBlock, drawingOverview } from "./ui.js";

const drawn = new Map();   // theme + source -> the reply, or {error}
const KEEP = 60;
let base = null, api = null;
const theme = () => (document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light");

// --- numbers: the same recipe as askdb/wave_analog.py si() (a test compares them) ---------------------------------

const PREFIXES = { "-15": "f", "-12": "p", "-9": "n", "-6": "µ", "-3": "m", 0: "", 3: "k", 6: "M", 9: "G" };
const MINUS = "−";

const exp10 = (v) => parseInt(Math.abs(v).toExponential(6).split("e")[1], 10);
const scaleOf = (e) => Number(`1e${e}`);   // exact, unlike 10 ** e
const prefixOf = (top) => (!top || !Number.isFinite(top) ? 0 : Math.max(-15, Math.min(9, Math.floor(exp10(top) / 3) * 3)));

// `digits` significant digits, no exponent form, no trailing zeros; a tie rounds away from zero (as Python's Decimal).
export function plain(value, digits) {
  if (value === 0) return "0";
  const decimals = Math.max(0, digits - 1 - exp10(value));
  if (decimals > 30 || Math.abs(value) > 1e30) return value.toPrecision(digits);   // far outside a signal: no toFixed
  let text = (value < 0 ? "-" : "") + Math.abs(value).toFixed(decimals);
  if (text.includes(".")) text = text.replace(/0+$/, "").replace(/\.$/, "");
  return text === "-0" || text === "" ? "0" : text;
}

export function si(value, unit = "", digits = 4) {
  value = Number(value);
  if (!Number.isFinite(value)) return "—";
  if (value === 0) return unit ? `0 ${unit}` : "0";
  let e = prefixOf(value);
  let mantissa = plain(value / scaleOf(e), digits);
  if (Math.abs(Number(mantissa)) >= 1000 && e < 9) {
    e += 3;
    mantissa = plain(value / scaleOf(e), digits);
  }
  const tail = PREFIXES[e] + unit;
  return tail ? `${mantissa.replace("-", MINUS)} ${tail}` : mantissa.replace("-", MINUS);
}

// Two numbers of one range with one prefix: "0.9~1.42 V".
export function siPair(lo, hi, unit = "") {
  const e = prefixOf(Math.max(Math.abs(lo), Math.abs(hi)));
  const one = (v) => plain(v / scaleOf(e), 3).replace("-", MINUS);
  return `${one(lo)}~${one(hi)} ${PREFIXES[e]}${unit}`.trim();
}

const ticksText = (t) => String(Math.round(t * 100) / 100);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// --- reading the picture: pure functions of the readout --------------------------------------------------------

// Which part of the figure a pointer at (x, y) (px of the picture) is over: a digital row, or an analog lane.
export function contextAt(ro, y) {
  let best = null, bestD = Infinity;
  const consider = (ctx, y0, y1) => {
    const d = y < y0 ? y0 - y : y > y1 ? y - y1 : 0;
    if (d < bestD) { best = ctx; bestD = d; }
  };
  (ro.rows || []).forEach((r, i) => consider({ kind: "row", index: i }, r.y0, r.y1));
  (ro.analog || []).forEach((a, i) => consider({ kind: "analog", index: i }, a.y0, a.y1));
  return best;
}

// The x range, y range and time range a context maps over.
export function planOf(ro, ctx) {
  const p = ctx.kind === "row" ? ro.rows[ctx.index] : ro.analog[ctx.index];
  return { x0: p.x0, x1: p.x1, y0: p.y0, y1: p.y1, t0: p.t0, t1: p.t1 };
}

// The time at x in a context, clamped to the plot: ticks in a row, the lane's own unit in an analog lane.
export function timeAt(ro, ctx, x) {
  const p = planOf(ro, ctx);
  const span = p.x1 - p.x0;
  return p.t0 + (clamp(x, p.x0, p.x1) - p.x0) / (span || 1) * (p.t1 - p.t0);
}

// The wave character of a lane at tick t: "=" cells say their label.
export function stateAt(lane, t) {
  const cells = lane.cells || [];
  if (!cells.length) return "";
  if (lane.period) {   // a clock: one run, level from its phase
    const u = (t + (lane.phase || 0)) / lane.period;
    const high = u - Math.floor(u) < 0.5;
    return (cells[0][2] === "n" ? !high : high) ? "1" : "0";
  }
  let cell = cells.find((c) => t >= c[0] && t < c[1]);
  if (!cell && t >= cells[cells.length - 1][1]) cell = cells[cells.length - 1];
  if (!cell) return "";
  const [, , state, label] = cell;
  if (state === "=" || (state >= "2" && state <= "9" && state.length === 1)) return label || "값";
  return state;
}

const column = (tr, x) => clamp(Math.floor((x - tr.x0) / ((tr.x1 - tr.x0) || 1) * tr.lo.length), 0, tr.lo.length - 1);

// [lo, hi] of an analog trace at x (picture px), or null (no data / outside the plot).
export function analogAt(tr, x) {
  if (!tr.lo || !tr.lo.length || x < tr.x0 - 0.5 || x > tr.x1 + 0.5) return null;
  const c = column(tr, x);
  return tr.lo[c] === null || tr.hi[c] === null ? null : [tr.lo[c], tr.hi[c]];
}

function analogParts(ro, x) {
  return (ro.analog || []).map((tr) => {
    const got = analogAt(tr, x);
    if (!got) return `${tr.name} —`;
    return `${tr.name} ${got[0] === got[1] ? si(got[0], tr.yunit || "") : siPair(got[0], got[1], tr.yunit || "")}`;
  });
}

// "t = 3.50틱 (35 ns) · clk 1 · valid 1 · data 0xA5 · vout 1.23 V" for the cursor at {x, y}.
export function describe(ro, at) {
  const ctx = contextAt(ro, at.y);
  if (!ctx) return "";
  const t = timeAt(ro, ctx, at.x);
  const parts = [];
  if (ctx.kind === "row") {
    const time = ro.tick && ro.tick.time ? ` (${si(t * ro.tick.time, ro.tick.unit || "s")})` : "";
    parts.push(`t = ${ticksText(t)}틱${time}`);
    for (const lane of ro.lanes || []) if (lane.row === ctx.index) parts.push(`${lane.name} ${stateAt(lane, t)}`.trim());
  } else {
    parts.push(`t = ${si(t, ro.analog[ctx.index].xunit || "")}`);
  }
  parts.push(...analogParts(ro, at.x));
  return parts.join(" · ");
}

// The second sentence when both A and B are pinned: Δt and, per analog trace, Δ value.
export function deltaText(ro, a, b) {
  const ca = contextAt(ro, a.y), cb = contextAt(ro, b.y);
  if (!ca || !cb) return "";
  const parts = [];
  if (ca.kind === "row" && cb.kind === "row") {
    const dt = timeAt(ro, cb, b.x) - timeAt(ro, ca, a.x);
    let text = `Δt ${ticksText(dt)}틱`;
    if (ro.tick && ro.tick.time) {
      const sec = Math.abs(dt) * ro.tick.time;
      text = `Δt ${ticksText(dt)}틱 (${si(dt * ro.tick.time, ro.tick.unit || "s")}${sec ? `, ${si(1 / sec, "Hz")}` : ""})`;
    }
    parts.push(text);
  } else if (ca.kind === "analog" && cb.kind === "analog") {
    const unit = ro.analog[ca.index].xunit || "";
    const dt = timeAt(ro, cb, b.x) - timeAt(ro, ca, a.x);
    parts.push(`Δt ${si(dt, unit)}${dt ? `, ${si(1 / Math.abs(dt), unit === "s" ? "Hz" : "")}` : ""}`);
  }
  for (const tr of ro.analog || []) {
    const va = analogAt(tr, a.x), vb = analogAt(tr, b.x);
    if (va && vb) parts.push(`Δ ${tr.name} ${si((vb[0] + vb[1]) / 2 - (va[0] + va[1]) / 2, tr.yunit || "")}`);
  }
  return parts.join(" · ");
}

// What the readout line says: the hover cursor if there is one, else the last pinned; and Δ when both are pinned.
export function readText(ro, hover, a, b) {
  if (!ro || ro.none) return "";
  const at = hover || b || a;
  if (!at) return "그림 위에 마우스를 올리거나 화살표 키로 값을 읽습니다.";
  const lines = [describe(ro, at)];
  if (a && b) lines.push(deltaText(ro, a, b));
  return lines.filter(Boolean).join(". ");
}

// One keyboard step, in px: a tick in a digital row, one column of an analog lane.
export function stepOf(ro, ctx) {
  const p = planOf(ro, ctx);
  if (ctx.kind === "row") return (p.x1 - p.x0) / ((p.t1 - p.t0) || 1);
  const tr = ro.analog[ctx.index];
  return (p.x1 - p.x0) / ((tr.lo && tr.lo.length) || 1);
}

// Where a cursor at `at` goes for a key (null: not a cursor key). x stays inside the plot of its context.
export function moveFor(ro, at, key, shift) {
  const ctx = contextAt(ro, at.y);
  if (!ctx) return null;
  const p = planOf(ro, ctx);
  const step = stepOf(ro, ctx) * (shift ? 10 : 1);
  let x;
  if (key === "ArrowLeft") x = at.x - step;
  else if (key === "ArrowRight") x = at.x + step;
  else if (key === "Home") x = p.x0;
  else if (key === "End") x = p.x1;
  else return null;
  return { x: clamp(x, p.x0, p.x1), y: clamp(at.y, p.y0, p.y1) };
}

// Click: the first click pins A, the next B, a third clears both and pins A.
export function pinNext(pins, at) {
  if (!pins.a || pins.b) return { a: at, b: null };
  return { a: pins.a, b: at };
}

// --- drawing it -------------------------------------------------------------------------------------------------

async function ask(source) {
  const key = `${theme()}\n${source}`;
  let found = drawn.get(key);
  if (found) return found;
  try {
    found = await api(`${base}/wiki/diagram`, "POST", { source, theme: theme(), lang: "wave" });
  } catch (error) {
    if (error.code !== "diagram") return { error: error.message || String(error) };   // not kept: tried again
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

const titleOf = (source) => {
  const found = /^\s*(?:제목|title)\s*:\s*(.+)$/im.exec(source);
  return found ? found[1].trim().slice(0, 80) : "";
};

function copyButton(label, text, key) {
  const button = btn(label, async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "복사했습니다";
    } catch {
      button.textContent = "복사하지 못했습니다";
    }
    setTimeout(() => { button.textContent = label; }, 1800);
  }, { kind: "quiet small", attrs: { "data-key": key } });
  return button;
}

function show(figure, source, reply) {
  if (reply.error && figure.failed) {   // an answer in the chat: its own note, never the code as the picture
    figure.replaceChildren(figure.failed(reply.error));
    return;
  }
  if (reply.error) {
    figure.replaceChildren(codeBlock(source, { lang: "wave" }),
      h("p", { class: "help wk-diagram-why", role: "note" }, reply.error));
    return;
  }
  const title = titleOf(source);
  figure.setAttribute("aria-label", `파형${title ? `: ${title}` : ""}. 화살표 키로 커서를 옮깁니다.`);
  const ro = reply.readout && !reply.readout.none ? reply.readout : null;
  const picture = h("img", { src: dataUrl(reply.svg), width: String(reply.width), height: String(reply.height),
    alt: `파형${title ? `: ${title}` : ""}` });
  const stage = h("div", { class: "wv-stage" }, picture);
  stage.style.setProperty("--wv-w", `${reply.width}px`);
  stage.style.setProperty("--wv-h", `${reply.height}px`);
  const view = h("div", { class: "wk-diagram-view wv-view" }, stage);
  const read = h("p", { class: "wv-read", "aria-live": "polite" });
  const code = codeBlock(source, { lang: "wave" });
  code.hidden = true;
  const toggle = btn("코드 보기", () => {
    code.hidden = !code.hidden;
    toggle.setAttribute("aria-expanded", String(!code.hidden));
    toggle.textContent = code.hidden ? "코드 보기" : "코드 닫기";
  }, { kind: "quiet small", attrs: { "aria-expanded": "false" } });
  const tools = h("div", { class: "row wv-tools" }, toggle,
    reply.wavedrom && copyButton("WaveDrom JSON 복사", reply.wavedrom, "wv-json"),
    reply.frozen && copyButton("자료 고정본 복사", reply.frozen, "wv-frozen"));
  const notes = reply.notes && reply.notes.length
    ? h("ul", { class: "wv-notes help" }, reply.notes.map((note) => h("li", null, String(note)))) : null;
  figure.replaceChildren(...[view, ro && read, notes, tools, code].filter(Boolean));
  drawingOverview(view, picture);
  const more = () => view.classList.toggle("wv-more", view.scrollLeft + view.clientWidth < view.scrollWidth - 1);
  view.addEventListener("scroll", more, { passive: true });
  if (typeof ResizeObserver === "function") new ResizeObserver(more).observe(view);
  more();
  if (ro) wire(figure, view, stage, picture, read, ro);
}

function wire(figure, view, stage, picture, read, ro) {
  const layer = h("div", { class: "wv-layer" });
  const cursor = (cls) => {
    const element = h("div", { class: `wv-cur ${cls}`, "aria-hidden": "true" });
    element.hidden = true;
    return element;
  };
  const hoverEl = cursor("wv-hover"), aEl = cursor("wv-a"), bEl = cursor("wv-b");
  layer.append(hoverEl, aEl, bEl);
  stage.append(layer);
  const state = { hover: null, a: null, b: null, last: null };

  const place = (element, at) => {
    element.hidden = !at;
    if (!at) return;
    const ctx = contextAt(ro, at.y);
    // an analog cursor crosses every analog lane (one time axis), a digital one its row
    const band = !ctx ? { y0: 0, y1: ro.h } : ctx.kind === "analog"
      ? { y0: Math.min(...ro.analog.map((a) => a.y0)), y1: Math.max(...ro.analog.map((a) => a.y1)) } : planOf(ro, ctx);
    element.style.setProperty("--wv-x", `${at.x}px`);
    element.style.setProperty("--wv-y0", `${band.y0}px`);
    element.style.setProperty("--wv-y1", `${band.y1}px`);
  };
  let lastText = null;
  const refresh = () => {
    place(hoverEl, state.hover);
    place(aEl, state.a);
    place(bEl, state.b);
    const text = readText(ro, state.hover, state.a, state.b);
    if (text !== lastText) { read.textContent = text; lastText = text; }
  };
  const at = (event) => {
    const box = picture.getBoundingClientRect();
    const scale = box.width / ro.w || 1;
    const x = (event.clientX - box.left) / scale, y = (event.clientY - box.top) / scale;
    const ctx = contextAt(ro, y);
    if (!ctx) return null;
    const p = planOf(ro, ctx);
    return { x: clamp(x, p.x0, p.x1), y: clamp(y, p.y0, p.y1) };
  };
  layer.addEventListener("pointermove", (event) => { state.hover = at(event); refresh(); });
  layer.addEventListener("pointerleave", () => { state.hover = null; refresh(); });
  layer.addEventListener("click", (event) => {
    const here = at(event);
    if (!here) return;
    const next = pinNext(state, here);
    state.a = next.a;
    state.b = next.b;
    state.last = state.b ? "b" : "a";
    refresh();
  });

  const keepVisible = (x) => {
    const left = view.scrollLeft, right = left + view.clientWidth;
    if (x < left + 8) view.scrollLeft = Math.max(0, x - 24);
    else if (x > right - 8) view.scrollLeft = x - view.clientWidth + 24;
  };
  const first = () => {
    const p = ro.rows && ro.rows.length ? ro.rows[0] : ro.analog[0];
    return { x: p.x0, y: p.y0 };
  };
  figure.addEventListener("keydown", (event) => {
    if (event.target !== figure) return;   // the buttons inside keep their own keys
    if (event.key === "Escape") {
      state.a = state.b = state.hover = null;
      refresh();
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      const here = state.hover || state.b || state.a || first();
      const next = pinNext(state, { ...here });
      state.a = next.a;
      state.b = next.b;
      state.hover = { ...here };   // the keys go on with a free cursor from here, so the next Enter pins B elsewhere
      refresh();
      event.preventDefault();
      return;
    }
    const current = state.hover || state.b || state.a || first();
    const moved = moveFor(ro, current, event.key, event.shiftKey);
    if (!moved) return;
    event.preventDefault();
    state.hover = moved;
    keepVisible(moved.x);
    refresh();
  });
  refresh();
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

// The `diagram` hook for lang "wave" (wikidiagram.js). `live`: the preview of the text being typed. `failed(why)`:
// what a drawing that cannot be drawn shows instead (the chat's note and 다시 그리기); without it the code stays
// with the reason under it (the wiki, where the code is being written).
export function waveNode(app, source, live = false, { failed } = {}) {
  base = app.base();
  api = app.api;
  const figure = h("figure", { class: "wk-diagram wv", tabindex: "0", role: "group", "aria-label": "파형을 그리는 중…" },
    failed ? h("p", { class: "help" }, "파형을 그리는 중…") : codeBlock(source, { lang: "wave" }));
  figure.failed = failed;
  figure.waveSource = source;   // not `.source`: wikidiagram.js repaints those as mermaid
  paint(figure, source, live ? 300 : 0);
  return figure;
}

new MutationObserver(() => {
  for (const figure of document.querySelectorAll("figure.wv")) if (figure.waveSource) paint(figure, figure.waveSource, 0);
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
