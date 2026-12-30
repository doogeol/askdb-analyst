// Answers with pictures by default (설정 › 대화 › 시각화 기본 포함; askdb/visuals.py has the notes and the server's
// repairs). Pure functions, no DOM: the level's words, numbers written as text, the chart a result table can make
// without asking the model again (차트로 보기), and the plain reading of a drawing that could not be drawn.

export const LEVELS = ["off", "less", "auto", "always"];
export const WORDS = { off: "끄기", less: "적게", auto: "자동", always: "많이" };
export const DEFAULT = "always";
export const levelOr = (value, fallback = DEFAULT) => (LEVELS.includes(value) ? value : fallback);

// Conversation choices use the same ids as visual_plan.requests. Treat missing/old fields as no selection.
const CHART_LABELS = {
  bar: "막대", line: "선", area: "영역", stacked: "누적 막대", scatter: "산점도",
  donut: "도넛", histogram: "히스토그램", kpi: "핵심 수치",
};
export const CHART_CHOICES = Object.keys(CHART_LABELS);
export const REQUIRED_LABELS = {
  chart: "차트(자동)", table: "표", flow: "흐름도", tree: "구조도", sequence: "시퀀스",
  state: "상태도", er: "관계도", mindmap: "마인드맵", timeline: "타임라인", wave: "신호 파형",
  ...CHART_LABELS,
};

export const requiredTypes = (value) => Array.isArray(value)
  ? Object.keys(REQUIRED_LABELS).filter((key) => value.includes(key)) : [];

// Level changes keep explicit picks, except for a deliberate switch to off. Apply both keys in one PATCH.
export function levelPatch(value, saved) {
  return (value ?? saved) === "off" ? { visuals: value, visual_required: [] } : { visuals: value };
}

export function requiredPatch(value, level) {
  const types = requiredTypes(value);
  return types.length && level === "off" ? { visual_required: types, visuals: "auto" } : { visual_required: types };
}

// Only the server's decision about this particular output can move it out of the collapsed evidence.
export function inlineSQL(plan, type) {
  if (!(type === "chart" || type === "table") || plan?.v !== 1 || !Array.isArray(plan.requests)) return false;
  const rows = plan.requests.slice(0, Object.keys(REQUIRED_LABELS).length);
  const choices = type === "chart" ? ["chart", ...CHART_CHOICES] : ["table"];
  return choices.some((key) => {
    const row = rows.find((r) => r?.type === key);
    return row?.status === "included" && row.source === "sql";
  });
}

// --- numbers written as text (askdb/visuals.py to_number; tests/test_visuals.py compares the two) ---------

const NUMBER = /^[₩$€£¥]?\s*([+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+))\s*(%|[A-Za-z가-힣]{1,4})?$/;
const GROUPED = /^(?:[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?|[+-]?\.\d+)$/;
const MULTIPLIERS = new Set(["천", "만", "억", "조", "k", "m", "b", "bn", "mn"]);
const EMPTY = new Set(["", "-", "–", "—"]);
const NONE = new Set(["n/a", "na", "null", "none"]);

// A number, null for an empty cell, or an Error thrown for anything else.
export function toNumber(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === "boolean") throw new Error("boolean");
  if (typeof value === "number") return value;
  const text = String(value).trim();
  if (EMPTY.has(text) || NONE.has(text.toLowerCase())) return null;
  const found = NUMBER.exec(text);
  if (!found || !GROUPED.test(found[1])) throw new Error(text);
  if (found[2] && MULTIPLIERS.has(found[2].toLowerCase())) throw new Error(text);
  return Number(found[1].replace(/,/g, ""));
}

const numberOrNot = (value) => {
  try { return toNumber(value); } catch { return undefined; }
};

// --- 차트로 보기: a chart from the result table alone ------------------------------------------------------

export const AUTO_MAX_ROWS = 60;      // more rows than this: no chart is offered
export const AUTO_FOLD_ROWS = 30;     // more rows than this: the chart starts folded
const MAX_SERIES = 3;
const SPREAD = 50;                    // series further apart than this in size are not put on one axis
const TIME_NAME = /(?:^|[_\s])(?:date|day|week|month|year|quarter|time|period|dt|ym|yyyymm)(?:$|[_\s])|날짜|일자|일시|연도|년도|년월|월|주차|분기|기간|시간|시각/i;
const TIME_VALUE = /^(?:(?:19|20)\d{2}(?:[-./]\d{1,2}(?:[-./]\d{1,2})?)?(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?|(?:19|20)\d{2}\s*년(?:\s*\d{1,2}\s*월)?|\d{1,2}\s*월|(?:19|20)\d{2}-?Q[1-4]|Q[1-4])$/i;
const ID_NAME = /(?:^|_)id$|^id_|번호$|코드$/i;

const isTime = (name, labels) => TIME_NAME.test(name) || (labels.length > 1 && labels.every((l) => TIME_VALUE.test(l)));

// {type, title, x, series, xname, reason} drawable by chart.js, or null when the table does not clearly suit one:
// one label column (a category or a time) and one to three number columns, 2 to 60 rows, labels not repeated.
export function autoChart(result) {
  if (!result || !Array.isArray(result.columns) || !Array.isArray(result.rows)) return null;
  const { columns, rows } = result;
  if (rows.length < 2 || rows.length > AUTO_MAX_ROWS || columns.length < 2) return null;
  const numeric = [], labels = [];
  columns.forEach((name, i) => {
    const values = rows.map((r) => r[i]);
    const real = values.filter((v) => v !== null && v !== undefined && v !== "");
    const numbers = real.every((v) => typeof v === "number" || (typeof v === "string" && numberOrNot(v) !== undefined && /\d/.test(v)));
    // A time ("1월", a column named 월) is an axis, never a measure, also when its cells read as numbers.
    const time = TIME_NAME.test(String(name)) || real.some((v) => typeof v === "string" && TIME_VALUE.test(v));
    if (real.length && numbers && !time) numeric.push(i);
    else labels.push(i);
  });
  if (labels.length !== 1) return null;
  const x = labels[0];
  let ys = numeric.filter((i) => !ID_NAME.test(String(columns[i])));
  if (!ys.length || ys.length > MAX_SERIES) return null;
  const xs = rows.map((r) => (r[x] === null || r[x] === undefined ? "" : String(r[x])));
  if (new Set(xs).size !== xs.length) return null;   // long form (repeated labels): a pivot, not a chart
  const series = ys.map((i) => ({ name: String(columns[i]), values: rows.map((r) => numberOrNot(r[i]) ?? null) }));
  const size = (s) => Math.max(...s.values.map((v) => Math.abs(v ?? 0)));
  const sizes = series.map(size).filter((v) => v > 0);
  let kept = series;
  if (sizes.length > 1 && Math.max(...sizes) / Math.min(...sizes) > SPREAD) kept = [series[0]];  // never two axes
  const time = isTime(String(columns[x]), xs);
  ys = kept.map((s) => s.name);
  const xname = String(columns[x]);
  return { type: time ? "line" : "bar", title: `${ys.join(", ")} (${xname}별)`, x: xs, xname, series: kept,
    reason: time ? `차트: ${xname}별 추이` : `차트: ${xname}별 비교` };
}

// --- a drawing that could not be drawn, read as plain lines ---------------------------------------------------

const HEADS = /^(?:flowchart|graph|sequenceDiagram|stateDiagram(?:-v2)?|erDiagram|timeline|제목\s*:|title\b)/i;
const ARROWS = /\s*(?:<<-->>|<<->>|-->>|->>|--\)|-\)|--x|-x|-->|->|~>|\.\.>|==>|-\.->|---)\s*/g;

// The lines of a diagram source as words a person can read: "A → B: 글". At most 40 lines.
export function asText(source) {
  const out = [];
  for (const raw of String(source ?? "").split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("%%") || HEADS.test(line) || /^(?:end|autonumber|activate|deactivate)\b/.test(line)) continue;
    const said = line.replace(/^(?:participant|actor)\s+/, "").replace(ARROWS, " → ").replace(/→ [+-](?=\S)/g, "→ ")
      .replace(/\s*[@#]\S+$/, "").replace(/\s+/g, " ").trim();
    if (said) out.push(said.slice(0, 200));
    if (out.length >= 40) break;
  }
  return out;
}

// What 다시 그리기 asks: the picture only, in the forms askdb draws.
export const redrawQuestion = (why) => "방금 답의 그림만 다시 그려 줘. 설명은 다시 쓰지 말고 그림 블록 하나만 써. "
  + "흐름·구조는 ```diagram, 주고받는 메시지는 ```mermaid sequenceDiagram, 상태는 ```mermaid stateDiagram-v2 로. "
  + `앞의 그림은 형식 오류였어${why ? `: ${String(why).slice(0, 160)}` : ""}.`;
