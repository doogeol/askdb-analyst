// 자동 시각화 (design-auto-visuals §G): the figures the server planned for an answer (askdb/visual_plan.py,
// entry.visual_plan), the 시각화 만들기 button, the quick actions of a table, the 근거 lines and the settings rows.
//
// The plan is stored JSON and so untrusted: `cleanPlan` keeps only the kinds and types this page knows, ids that
// match ID, and arrays cut to CAPS. Text goes in through h() children only; the geometry of a data bar or a
// sparkline is set with setAttribute from numbers checked with Number.isFinite, colour comes from classes.
// The pure helpers (cleanPlan, barPercents, sparkGeometry, the lines of text) touch no DOM: tests/test_visualplan_static.py
// runs them in a bare JavaScript engine.
import { h, btn, fill, num } from "./ui.js";
import { toNumber, WORDS, levelOr } from "./visuals.js";

export const ID = /^vp-[0-9a-f]{8}$/;
export const CAPS = { figures: 8, rows: 30, columns: 40, tiles: 6, series: 8, points: 500, decisions: 12, first: 4 };
const CHART_TYPES = ["line", "area", "bar", "stacked", "scatter", "donut"];
const TYPES = { chart: [...CHART_TYPES, "histogram"], kpi: ["kpi"], table: ["table", "matrix"],
  diagram: ["flow", "tree", "sequence", "er", "timeline", "state", "wave"] };
const CATEGORIES = ["chart", "table", "flow", "diagram", "mindmap", "timeline", "wave"];
const FROM = ["sql", "md_table", "list", "text", "fence"];
const LANGS = ["diagram", "mermaid", "wave", "mindmap"];

// --- the contract, read defensively ----------------------------------------------------------------------------

const fin = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const str = (v, max = 200) => (typeof v === "string" ? v.slice(0, max) : typeof v === "number" && Number.isFinite(v) ? String(v) : "");
const list = (v, max) => (Array.isArray(v) ? v.slice(0, max) : []);
const index = (v, count) => (Number.isInteger(v) && v >= 0 && v < count ? v : null);

function cleanChart(spec) {
  if (!spec || typeof spec !== "object" || !CHART_TYPES.includes(spec.type)) return null;
  const series = list(spec.series, CAPS.series).map((s) => ({ name: str(s?.name, 80),
    values: list(s?.values, CAPS.points).map(fin) }));
  const x = list(spec.x, CAPS.points).map((v) => str(v, 80));
  const xv = Array.isArray(spec.xv) ? list(spec.xv, CAPS.points).map(fin) : null;
  if (!series.length || (!x.length && !xv)) return null;
  const out = { type: spec.type, title: "", x, series, xname: str(spec.xname, 80) };
  if (xv) out.xv = xv;
  if (spec.folded === true) out.folded = true;
  return out;
}

function cleanTable(table) {
  if (!table || typeof table !== "object") return null;
  const columns = list(table.columns, CAPS.columns).map((c) => str(c, 80));
  if (!columns.length) return null;
  const rows = list(table.rows, CAPS.rows).filter(Array.isArray).map((row) => columns.map((_, i) => {
    const v = row[i];
    if (v === null || v === undefined) return null;
    return typeof v === "number" ? fin(v) : str(v, 500);
  }));
  const pick = (v) => [...new Set(list(v, CAPS.columns).map((i) => index(i, columns.length)).filter((i) => i !== null))];
  const bars = pick(table.bars);
  const spark = pick(table.spark).filter((i) => !bars.includes(i));
  return { columns, rows, bars, spark: spark.length >= 4 ? spark : [] };
}

function cleanFigure(raw, n) {
  if (!raw || typeof raw !== "object" || !ID.test(String(raw.id))) return null;
  const types = TYPES[raw.kind];
  if (!types || !types.includes(raw.type)) return null;
  const fig = { id: raw.id, n, kind: raw.kind, type: raw.type, caption: str(raw.caption, 200),
    category: CATEGORIES.includes(raw.category) ? raw.category : (raw.kind === "table" ? "table" : raw.kind === "diagram" ? "diagram" : "chart"),
    source: { from: FROM.includes(raw.source?.from) ? raw.source.from : "text",
      n: Number.isInteger(raw.source?.n) && raw.source.n >= 0 && raw.source.n <= 9999 ? raw.source.n : 0,
      label: str(raw.source?.label, 40) },
    score: Math.min(1, Math.max(0, fin(raw.score) ?? 0)) };
  if (raw.kind === "chart") {
    fig.spec = cleanChart(raw.spec);
    return fig.spec ? fig : null;
  }
  if (raw.kind === "kpi") {
    fig.tiles = list(raw.tiles, CAPS.tiles).map((t) => ({ label: str(t?.label, 80), value: str(t?.value, 80) }))
      .filter((t) => t.label || t.value);
    return fig.tiles.length >= 2 ? fig : null;
  }
  if (raw.kind === "table") {
    fig.table = cleanTable(raw.table);
    return fig.table && fig.table.rows.length ? fig : null;
  }
  fig.lang = LANGS.includes(raw.lang) ? raw.lang : null;
  fig.text = typeof raw.text === "string" ? raw.text.slice(0, 20000) : "";
  return fig.lang && fig.text.trim() ? fig : null;
}

// The plan as the page draws it, or null for anything that is not a version 1 plan. `n` of a figure is its place in
// the stored list (the number the server's figure(entry, n) and the dashboard pin use), also when others are skipped.
export function cleanPlan(plan) {
  if (!plan || typeof plan !== "object" || plan.v !== 1) return null;
  const figures = [];
  list(plan.figures, CAPS.figures).forEach((raw, n) => {
    const fig = cleanFigure(raw, n);
    if (fig && !figures.some((f) => f.id === fig.id)) figures.push(fig);
  });
  const decisions = list(plan.decisions, CAPS.decisions).filter((d) => d && typeof d === "object")
    .map((d) => ({ what: str(d.what, 60), made: typeof d.made === "string" && d.made ? d.made.slice(0, 40) : null, why: str(d.why, 200) }));
  return { level: levelOr(plan.level, "auto"), forced: plan.forced === true, ms: fin(plan.ms) ?? 0, figures, decisions };
}

// --- words ------------------------------------------------------------------------------------------------------

// "출처: SQL 결과 · 자동", made by hand "· 직접 만듦", a model fence drawn again "출처: 모델 그림 1 · 다시 그림".
export function footText(fig, plan) {
  const label = fig.source.label || (fig.source.from === "sql" ? "SQL 결과" : "답");
  return `출처: ${label} · ${fig.source.from === "fence" ? "다시 그림" : plan?.forced ? "직접 만듦" : "자동"}`;
}

// 근거: "SQL 결과 → 선 그래프 · 12행, 시간+값 → 선 그래프" / "답의 글 → 만들지 않음 · 건너뜀: 순서 2단계뿐".
export const decisionLine = (d) => `${d.what} → ${d.made || "만들지 않음"} · ${d.why}`;

// "시각화 모드: 자동 · 그림 3개 · 4.2ms" (+ " · 직접 만듦").
export function summaryLine(plan) {
  const ms = Number.isFinite(plan.ms) ? `${Math.round(plan.ms * 10) / 10}ms` : "";
  return ["시각화 모드: " + (WORDS[plan.level] || WORDS.auto), `그림 ${plan.figures.length}개`, ms, plan.forced && "직접 만듦"]
    .filter(Boolean).join(" · ");
}

export const WANTS = [["chart", "그래프로", "그래프를"], ["flow", "흐름도로", "흐름도를"],
  ["diagram", "다이어그램으로", "다이어그램을"], ["timeline", "타임라인으로", "타임라인을"]];
const MAKING = "만드는 중…";
const NONE = "그릴 만한 내용을 찾지 못했습니다. 근거에서 이유를 볼 수 있습니다.";
const FAILED = "그림을 만들지 못했습니다. 다시 시도해 주세요.";

// What the status line says after a request: `data` is the route's reply, `want` the quick action or null.
export function resultText(data, want) {
  const plan = cleanPlan(data?.visual_plan);
  if (!plan) return FAILED;
  if (!want) return plan.figures.length ? `그림 ${plan.figures.length}개를 만들었습니다.` : NONE;
  if (Number.isInteger(data.added) && data.added > 0) return "그림 1개를 추가했습니다.";
  const word = (WANTS.find((w) => w[0] === want) || ["", "", "그림을"])[2];
  const why = String(plan.decisions[0]?.why || "").replace(/^건너뜀:\s*/, "");
  return `이 표로는 ${word} 만들 수 없습니다${why ? `: ${why}` : "."}`;
}

// --- numbers of a table figure ----------------------------------------------------------------------------------

const asNumber = (cell) => {
  try { return toNumber(cell); } catch { return null; }
};

// The length of each data bar as 0..100 of the column's largest value, or null for a column with a negative value
// (it gets no bars: a bar cannot show a sign). A cell that is no number has null.
export function barPercents(cells) {
  const values = cells.map(asNumber);
  const real = values.filter((v) => v !== null && Number.isFinite(v));
  if (!real.length || real.some((v) => v < 0)) return null;
  const top = Math.max(...real);
  return values.map((v) => (v === null || !Number.isFinite(v) ? null : top > 0 ? Math.round((v / top) * 1000) / 10 : 0));
}

// One row's trend as an SVG polyline: min-max scaled in this row, at least 4 numbers, the last point marked.
// `label` is the reading for a screen reader, at most 12 of the cells as written ("추이: 12 → 18 → 25").
export function sparkGeometry(cells, width = 72, height = 18) {
  const pad = 2;
  const points = cells.map((c, i) => ({ i, v: asNumber(c), text: String(c) })).filter((p) => p.v !== null && Number.isFinite(p.v));
  if (points.length < 4 || cells.length < 2) return null;
  const lo = Math.min(...points.map((p) => p.v)), hi = Math.max(...points.map((p) => p.v));
  const xs = (i) => pad + (i * (width - 2 * pad)) / (cells.length - 1);
  const ys = (v) => (hi === lo ? height / 2 : pad + (1 - (v - lo) / (hi - lo)) * (height - 2 * pad));
  const at = points.map((p) => [Math.round(xs(p.i) * 10) / 10, Math.round(ys(p.v) * 10) / 10]);
  const step = points.length > 12 ? (points.length - 1) / 11 : 1;
  const shown = points.length > 12 ? Array.from({ length: 12 }, (_, k) => points[Math.round(k * step)]) : points;
  return { points: at.map((p) => p.join(",")).join(" "), last: at[at.length - 1], width, height,
    label: `추이: ${shown.map((p) => p.text).join(" → ")}` };
}

const cellString = (v) => (v === null || v === undefined ? "–" : typeof v === "number" ? num(v) : String(v));
const isNumberColumn = (rows, i) => {
  const real = rows.map((r) => r[i]).filter((v) => v !== null && v !== "");
  return real.length > 0 && real.every((v) => typeof v === "number" || asNumber(v) !== null);
};

// --- SVG (attributes from checked numbers, colours by class) ----------------------------------------------------

const NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs, ...children) {
  const el = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (typeof value === "number") { if (Number.isFinite(value)) el.setAttribute(key, String(value)); } else if (typeof value === "string") el.setAttribute(key, value);
  }
  el.append(...children);
  return el;
}

const barSvg = (percent) => svg("svg", { class: "vp-bar", viewBox: "0 0 100 8", preserveAspectRatio: "none", "aria-hidden": "true", focusable: "false" },
  svg("rect", { class: "vp-bar-bg", x: 0, y: 0, width: 100, height: 8 }),
  svg("rect", { class: "vp-bar-fill", x: 0, y: 0, width: Math.min(100, Math.max(0, percent)), height: 8 }));

function sparkSvg(cells) {
  const g = sparkGeometry(cells);
  if (!g) return null;
  return svg("svg", { class: "vp-spark", viewBox: `0 0 ${g.width} ${g.height}`, role: "img", "aria-label": g.label, focusable: "false" },
    svg("polyline", { class: "vp-spark-line", points: g.points }),
    svg("circle", { class: "vp-spark-last", cx: g.last[0], cy: g.last[1], r: 2 }));
}

// --- the figures ------------------------------------------------------------------------------------------------

function tableNode(fig, entry) {
  const { columns, rows, bars, spark } = fig.table;
  const sparkHead = spark.length ? 1 : 0;
  const percents = new Map(bars.map((i) => [i, barPercents(rows.map((r) => r[i]))]));
  const numeric = columns.map((_, i) => isNumberColumn(rows, i));
  const head = h("tr", null,
    sparkHead > 0 && h("th", { scope: "col" }, "추이"),
    columns.map((c, i) => h("th", { scope: "col", class: numeric[i] ? "n" : null }, c)));
  const body = rows.map((row, r) => h("tr", null,
    sparkHead > 0 && h("td", { class: "vp-spark-cell" }, sparkSvg(spark.map((i) => row[i]))),
    row.map((cell, i) => {
      const found = percents.get(i);
      const percent = found ? found[r] : null;
      return h("td", { class: [numeric[i] ? "n" : null, percent !== null && percent !== undefined ? "vp-bar-cell" : null, i >= 2 ? "vp-late" : null]
        .filter(Boolean).join(" ") || null },
      cell === null ? h("span", { class: "null" }, "–") : h("span", { class: "vp-num" }, cellString(cell)),
      percent !== null && percent !== undefined && barSvg(percent));
    })));
  return h("div", { class: "tablewrap vp-tablewrap", tabindex: "0", role: "region", "aria-label": fig.caption || "표",
    "data-scroll": `${entry.id}-${fig.id}` }, h("table", { class: "vp-table" }, h("thead", null, head), h("tbody", null, body)));
}

const kpiNode = (fig) => h("dl", { class: "vp-kpi" }, fig.tiles.map((t) =>
  h("div", { class: "vp-tile" }, h("dt", null, t.label), h("dd", null, t.value))));

// Hidden in this tab only (never stored): "entry/figure".
const hidden = new Set();
const hosts = new Map();      // entry id -> {refresh, status}

function bodyOf(fig, entry, ctx) {
  try {
    if (fig.kind === "chart") return ctx.chart(fig.spec);
    if (fig.kind === "kpi") return kpiNode(fig);
    if (fig.kind === "table") return tableNode(fig, entry);
    return ctx.diagram(fig.text, fig.lang, fig.n);  // the drawer has its own 코드 보기
  } catch {
    return null;
  }
}

function figureNode(fig, plan, entry, ctx) {
  const content = bodyOf(fig, entry, ctx);
  if (!content) return null;
  const key = `${entry.id}/${fig.id}`;
  const acts = h("span", { class: "vp-acts" },
    btn("숨기기", () => {
      hidden.add(key);
      const next = node.nextElementSibling?.querySelector?.(".vp-hide") || node.previousElementSibling?.querySelector?.(".vp-hide");
      const section = node.closest(".vp");
      node.remove();
      if (section && !section.querySelector(".vp-fig")) section.remove();
      next?.focus({ preventScroll: true });
    }, { kind: "quiet small vp-hide", attrs: { "data-key": `${entry.id}-${fig.id}-hide` } }));
  const node = h("figure", { class: "vp-fig", id: fig.id, "data-kind": fig.kind, "data-type": fig.type },
    fig.caption && h("figcaption", null, fig.caption),
    h("div", { class: "vp-fig-body" }, content),
    h("div", { class: "vp-foot" }, h("span", { class: "vp-src" }, footText(fig, plan)), acts));
  return ctx.pin ? ctx.pin(node, fig.n) : node;
}

function planNode(entry, plan, ctx) {
  const shown = plan.figures.filter((f) => !hidden.has(`${entry.id}/${f.id}`));
  if (!shown.length) return null;
  const first = shown.slice(0, CAPS.first).map((f) => figureNode(f, plan, entry, ctx)).filter(Boolean);
  const rest = shown.slice(CAPS.first);
  const more = rest.length ? h("details", { class: "vp-more", ontoggle: (e) => {
    const box = e.currentTarget;
    if (box.open && !box.querySelector(".vp-fig")) box.append(...rest.map((f) => figureNode(f, plan, entry, ctx)).filter(Boolean));
  } }, h("summary", { "data-key": `${entry.id}-vp-more` }, `그림 ${rest.length}개 더 보기`)) : null;
  if (!first.length && !more) return null;
  return h("section", { class: "vp", "aria-label": `${plan.forced ? "직접 만든" : "자동으로 만든"} 그림 ${shown.length}개` }, first, more);
}

// The place of an answer's figures: always there (so that a button can fill it later), empty when there is nothing
// to draw. `ctx`: chart(spec) -> node, diagram(text, lang, n) -> node, pin(node, n) -> node, legacy() -> node|null (the
// folded 차트로 보기 of an answer without a plan), post(target, want) -> Promise<reply>, changed().
export function figuresNode(entry, ctx) {
  const status = h("p", { class: "vp-status", role: "status" });
  const body = h("div", { class: "vp-body" });
  const host = h("div", { class: "vp-host" }, status, body);
  const refresh = () => {
    if (!entry.visual_plan) { fill(body, ctx.legacy ? ctx.legacy() : null); return; }
    const plan = cleanPlan(entry.visual_plan);
    fill(body, plan ? planNode(entry, plan, ctx) : null);
  };
  hosts.set(entry.id, { refresh, status });
  refresh();
  return host;
}

// --- asking for figures ----------------------------------------------------------------------------------------

const pending = new Set();

async function request(entry, ctx, target, want, button) {
  if (pending.has(entry.id)) return;
  pending.add(entry.id);
  const label = button?.querySelector(".btn-lbl");
  const was = label?.textContent;
  const say = (text) => { const found = hosts.get(entry.id); if (found) found.status.textContent = text; };
  say(MAKING);
  if (button) { button.setAttribute("aria-busy", "true"); button.setAttribute("aria-disabled", "true"); }
  if (label) label.textContent = MAKING;
  try {
    const data = await ctx.post(target, want);
    if (!cleanPlan(data?.visual_plan)) throw new Error("plan");
    entry.visual_plan = data.visual_plan;
    hosts.get(entry.id)?.refresh();
    ctx.changed?.();
    say(resultText(data, want));
  } catch {
    say(FAILED);
  } finally {
    pending.delete(entry.id);
    if (button) { button.removeAttribute("aria-busy"); button.removeAttribute("aria-disabled"); }
    if (label && was) label.textContent = was;
  }
}

// 시각화 만들기: in the foot of an answer (the whole answer, every figure the planner can make).
export function footButton(entry, ctx) {
  const button = btn(h("span", { class: "btn-lbl" }, "시각화 만들기"), () => request(entry, ctx, null, null, button),
    { kind: "quiet small", glyph: "spark", attrs: { "data-key": `${entry.id}-vp-make`, "aria-label": "시각화 만들기", "data-tip": "시각화 만들기" } });
  return button;
}

// 그래프로 · 흐름도로 · 다이어그램으로 · 타임라인으로, for one table: {from: "sql"|"md_table", n}.
export function quickActions(entry, target, ctx) {
  const group = h("div", { class: "vp-quick", role: "group", "aria-label": "이 표를 그림으로" });
  for (const [want, label] of WANTS) {
    group.append(btn(label, () => request(entry, ctx, target, want, null),
      { kind: "quiet small", attrs: { "data-key": `${entry.id}-vq-${target.from}-${target.n}-${want}` } }));
  }
  return group;
}

// --- 근거 (basis.js) ---------------------------------------------------------------------------------------------

export const hasPlan = (entry) => !!entry.visual_plan && !!cleanPlan(entry.visual_plan);

// "왜 이 그림이 만들어졌나": one line per decision and the mode line. null without a plan.
export function basisLines(entry) {
  const plan = cleanPlan(entry.visual_plan);
  if (!plan) return null;
  const id = `basis-v-${entry.id}`;
  return h("section", { class: "basis-sec vp-basis", "aria-labelledby": id },
    h("h3", { id }, "왜 이 그림이 만들어졌나"),
    plan.decisions.length > 0 && h("ul", { class: "vp-why" }, plan.decisions.map((d) => h("li", null, decisionLine(d)))),
    h("p", { class: "how-tokens" }, summaryLine(plan)));
}

// --- 설정 › 대화 (settings.js) -----------------------------------------------------------------------------------

export const TYPE_KEYS = ["chart", "table", "flow", "diagram", "mindmap", "timeline", "wave"];
export const TYPE_ROWS = [["chart", "그래프", ""], ["table", "표(데이터 막대)", ""], ["flow", "흐름도", ""], ["diagram", "다이어그램", ""],
  ["mindmap", "마인드맵", "마인드맵 그림으로 그립니다"], ["timeline", "타임라인", ""], ["wave", "파형", "0과 1의 신호 표를 파형으로 그립니다"]];
export const MAX_DEFAULT = 4;

// The saved switches, every key a boolean (a key the file lacks is on).
export const typesOr = (value) => Object.fromEntries(TYPE_KEYS.map((k) => [k, value && typeof value === "object" ? value[k] !== false : true]));
export const maxOr = (value) => (Number.isInteger(value) && value >= 1 && value <= 8 ? value : MAX_DEFAULT);

export const LEVEL_HELP = {
  auto: "답의 수치·절차·일정에 맞는 그림을 앱이 만듭니다(AI 호출 없음).",
  always: "기준을 낮춰 더 많은 그림을 만듭니다.",
  less: "가장 쓸모 있는 그림 하나만 만듭니다.",
  off: "그림을 만들지 않습니다. 답 아래 '시각화 만들기'로 직접 만들 수 있습니다.",
};

// The fieldset 만들 그림 종류 and the number 그림 수; `draft` has visual_types, visual_max and visuals. `changed()` is
// called after an edit. `.sync()` follows a change of 시각화 모드 (under 끄기 both are disabled, not hidden).
export function settingsRows(draft, changed) {
  const boxes = new Map();
  const legend = h("legend", { class: "label" }, "만들 그림 종류");
  const set = h("fieldset", { class: "options-list vp-types" }, legend,
    TYPE_ROWS.map(([key, label, help]) => {
      const box = h("input", { type: "checkbox", checked: draft.visual_types[key] !== false, "data-key": `visual-type-${key}`,
        "aria-describedby": help ? `visual-type-${key}-help` : null,
        onchange: () => { draft.visual_types[key] = box.checked; changed(); } });
      boxes.set(key, box);
      return h("div", { class: "vp-type" }, h("label", { class: "check" }, box, h("span", null, label)),
        help && h("p", { class: "help", id: `visual-type-${key}-help` }, help));
    }));
  const input = h("input", { type: "number", class: "input", id: "visual-max", min: "1", max: "8", step: "1", inputmode: "numeric",
    value: String(draft.visual_max), "data-key": "visual-max", "aria-describedby": "visual-max-help" });
  const problem = h("p", { class: "error", id: "visual-max-error", role: "alert", hidden: true }, "그림 수는 1~8입니다.");
  input.addEventListener("input", () => {
    const n = Number(input.value);
    const ok = input.value.trim() !== "" && Number.isInteger(n) && n >= 1 && n <= 8;
    problem.hidden = ok;
    input.setAttribute("aria-invalid", String(!ok));
    if (ok) { draft.visual_max = n; changed(); }
  });
  input.addEventListener("change", () => { input.value = String(draft.visual_max); problem.hidden = true; input.removeAttribute("aria-invalid"); });
  const count = h("div", { class: "field vp-max" }, h("label", { for: "visual-max" }, "그림 수"), input,
    h("p", { class: "help", id: "visual-max-help" }, "답 하나에 자동으로 넣는 그림의 최대 개수. '많이'는 2개 더."), problem);
  const node = h("div", { class: "vp-settings" }, set, count);
  node.sync = () => {
    const off = draft.visuals === "off";
    set.disabled = off;
    input.disabled = off;
  };
  node.sync();
  return node;
}
