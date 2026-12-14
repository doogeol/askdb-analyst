// 기준: the definitions answers follow, and the decisions a person still has to make.
import { h, icon, fill, btn, busy, callout, codeBlock, copyText, dataTable, emptyState, errorCallout,
  num, skeleton, toast } from "./ui.js";
import { reviewHead, reviewTop } from "./evals.js";

const WAREHOUSE = { reviewed: ["good", "확정"], draft: ["warn", "확인 필요"], broken: ["crit", "계산 오류"], inferred: ["", "자동 추정"] };
const FILE = { draft: ["warn", "확인 필요"], reviewed: ["good", "확정"], rejected: ["", "사용 안 함"] };
const DONE = { reviewed: "확정했습니다", rejected: "사용 안 함으로 바꿨습니다", draft: "확정을 취소했습니다" };

let app, root, column, top, allTables = false;
let head = null, headFor = "";
const open = new Set(), runs = new Map(), notes = new Map();

export function init(given) {
  app = given;
  column = h("div", { class: "pg-body" });
  root = document.getElementById("v-review");
  top = reviewTop("AI가 답할 때 따르는 계산식과 표 연결입니다(검수). 확정한 것만 공식 정의로 씁니다.");
  root.append(h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "기준 내용" }, h("div", { class: "column" }, top, column)));
}

// The header differs by mode and names the project in app mode: it is rebuilt when either changes.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id} ${app.advanced()}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const next = reviewHead(app, "review");
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

export function reset() {
  open.clear();
  runs.clear();
  notes.clear();
  allTables = false;
  fill(column);
}

const syncing = () => app.state.project?.busy === "sync";

// Whether the file says something the warehouse does not show yet.
function pending(file, warehouse) {
  if (file === null || warehouse === "broken") return false;
  return file === "rejected" ? warehouse !== null : file !== warehouse;
}

const chip = ([tone, word]) => h("span", { class: `chip ${tone}`.trim() },
  tone === "good" && icon("tick"), (tone === "warn" || tone === "crit") && icon("warn"), word);

const copyPath = (key) => btn("파일 위치 복사", () => copyText(app.state.review.overrides.path, null),
  { kind: "small", glyph: "copy", attrs: { "data-key": key } });

// The count of a group is a chip beside its heading ("표 한 줄의 의미" 9), not a part of the words.
const group = (title, count, help, ...children) => h("section", { class: "group" },
  h("h2", null, title, count != null && h("span", { class: "count", "aria-label": `${count}개` }, String(count))),
  help && h("p", { class: "help" }, help), children);

// The items of one group are rows of one card, not a card each.
const rowsCard = (items) => h("div", { class: "card rowcard" }, items);

export function paint() {
  const { project, review: data, reviewError } = app.state;
  paintHead();
  if (reviewError) {
    fill(column, errorCallout(reviewError, "기준을 불러오지 못했습니다."),
      h("div", { class: "row" }, btn("다시 시도", async () => { await app.loadReview(); paint(); })));
    return;
  }
  if (!project || !data) { fill(column, skeleton()); return; }
  const fileError = !data.overrides.editable && callout("crit", [
    h("p", null, "모든 변경 버튼은 파일을 고칠 때까지 사용할 수 없습니다."),
    codeBlock(data.overrides.error || ""),
  ], { head: "기준 파일을 읽을 수 없어 여기서는 바꿀 수 없습니다.", action: copyPath("path-error") });
  const problems = data.problems.length > 0 && group("고쳐야 할 문제", data.problems.length, null,
    data.problems.map((p) => callout("crit", h("p", { class: "message" }, p))));

  if (!data.warehouse) {
    fill(column, fileError, emptyState({ glyph: "check", title: "동기화하면 기준을 확인할 수 있어요",
      text: "자료에서 찾은 계산식과 표 연결이 여기에 나타납니다.",
      actions: btn("자료로 가기", () => app.go("sources"), { kind: "primary" }) }));
    return;
  }
  const nothing = !data.metrics.length && !data.joins.length && !data.tables.length && !app.state.rules.length;
  fill(column,
    syncing() && callout("info", h("p", null, "동기화 중에는 바꿀 수 없습니다.")),
    problems, fileError,
    data.metrics.length > 0 && group("계산식", data.metrics.length,
      "매출·재구매율처럼 자주 묻는 숫자를 어떻게 계산할지 정합니다.", rowsCard(data.metrics.map(metricCard))),
    data.joins.length > 0 && group("표 연결", data.joins.length,
      "서로 다른 표를 어떤 값으로 이을지 정합니다. 잘못 이으면 합계가 부풀 수 있습니다.", rowsCard(data.joins.map(joinCard))),
    data.tables.length > 0 && grains(data.tables),
    app.state.rules.length > 0 && rules(app.state.rules),
    nothing && emptyState({ glyph: "check", title: "확인할 기준이 없습니다",
      text: "자주 묻는 숫자의 계산식을 기준 파일에 적어 두면 AI가 그대로 따릅니다.", actions: copyPath("path-empty") }));
}

// A decision writes one status into overrides.yml, then everything is reread.
async function decide(button, kind, key, body, status) {
  notes.delete(key);
  await busy(button, async () => {
    try {
      await app.api(`${app.base()}/review/${kind}`, "POST", { ...body, status, sha: app.state.review.overrides.sha });
      toast(`${DONE[status]}. 다음 동기화부터 반영됩니다.`);
    } catch (error) {
      notes.set(key, error);
    }
    await Promise.all([app.loadReview(), app.loadProject()]).catch((error) => app.fail(error));
  });
  app.render();
}

function note(key) {
  const error = notes.get(key);
  if (!error) return null;
  const stale = error.code === "stale";
  return callout("warn", [
    stale && h("p", null, error.message),
    error.snippet && codeBlock(error.snippet),
  ], { head: stale ? "그 사이 기준 파일이 바뀌어 다시 불러왔습니다. 한 번 더 눌러 주세요." : error.message });
}

function actions(kind, key, body, choices) {
  const locked = syncing() || !app.state.review.overrides.editable;
  const why = syncing() ? "동기화 중에는 바꿀 수 없습니다." : "기준 파일을 읽을 수 없습니다.";
  return choices.length > 0 && h("div", { class: "acts" }, choices.map(([label, status, tone = "", refused]) =>
    btn(label, (e) => decide(e.currentTarget, kind, key, body, status), { kind: `small ${tone}`, attrs: {
      disabled: locked || !!refused, title: locked ? why : refused || null, "data-key": `${key}:${status}` } })));
}

const toggle = (key, label, opened, closed) => btn(open.has(key) ? opened : closed || label, async () => {
  if (open.has(key)) open.delete(key); else open.add(key);
  paint();
}, { kind: "quiet small", attrs: { "aria-expanded": String(open.has(key)), "data-key": key } });

function metricCard(metric) {
  const key = `m:${metric.name}`;
  const broken = metric.warehouse_status === "broken" || !!metric.error;
  const status = metric.file_status === null ? WAREHOUSE[metric.warehouse_status] : FILE[metric.file_status] || ["", metric.file_status];
  const refused = broken ? "계산 오류가 있어 확정할 수 없습니다." : null;
  const choices = {
    draft: [["확정", "reviewed", "primary", refused], ["사용 안 함", "rejected"]],
    reviewed: [["확정 취소", "draft"]],
    rejected: [["다시 사용", "draft"]],
  }[metric.file_status] || [];
  const run = runs.get(metric.name);
  const preview = btn(open.has(`${key}:run`) ? "미리 보기 닫기" : "결과 미리 보기", (e) => {
    if (open.has(`${key}:run`)) { open.delete(`${key}:run`); paint(); return undefined; }
    return busy(e.currentTarget, async () => {
      try {
        runs.set(metric.name, await app.query(metric.sql || ""));
      } catch (error) {
        runs.set(metric.name, { error });
      }
      open.add(`${key}:run`);
    }).then(paint);
  }, { kind: "quiet small", attrs: { "aria-expanded": String(open.has(`${key}:run`)), "data-key": `${key}:run` } });
  // Line one: the name, the technical name, the state. Line two: the two quiet buttons. The actions that exist stand at the right.
  return h("div", { class: "item" },
    notes.has(key) && h("div", null, note(key)),
    h("div", { class: "info" },
      h("h3", null, h("span", { class: "nm", title: metric.description || metric.name }, metric.description || metric.name),
        metric.description && metric.description !== metric.name && h("span", { class: "tech", lang: "en", translate: "no", title: metric.name }, metric.name),
        status && chip(status),
        broken && status?.[1] !== "계산 오류" && chip(WAREHOUSE.broken),
        pending(metric.file_status, metric.warehouse_status) && h("span", { class: "chip accent" }, "다음 동기화에 반영")),
      h("div", { class: "more" }, preview, app.advanced() && toggle(`${key}:sql`, "계산식 보기", "계산식 닫기"))),
    actions("metrics", key, { name: metric.name }, choices),
    broken && callout("crit", metric.error && codeBlock(metric.error), { head: "이 계산식은 실행되지 않습니다." }),
    open.has(`${key}:run`) && run && h("div", null, run.error ? errorCallout(run.error, "실행하지 못했습니다.")
      : dataTable(run, { first: 8, key: `${key}:table`, label: `${metric.name} 결과` })),
    app.advanced() && open.has(`${key}:sql`) && h("div", null, codeBlock(metric.sql || "", { lang: "sql", key: `${key}:copy` })));
}

function sentence(relationship, left, right) {
  return {
    many_to_one: `'${left}' 여러 건이 '${right}' 1건에 연결됩니다.`,
    one_to_one: `'${left}' 1건이 '${right}' 1건에 연결됩니다.`,
    one_to_many: `'${left}' 1건에 '${right}' 여러 건이 연결됩니다. 합계가 중복될 수 있습니다.`,
    many_to_many: "여러 건끼리 연결됩니다. 합계가 중복될 수 있습니다.",
  }[relationship] || relationship;
}

const split = (end) => {
  const at = end.lastIndexOf(".");
  return [app.friendly(end.slice(0, at)), end.slice(at + 1)];
};

function joinCard(join) {
  const key = `j:${join.left}=${join.right}`;
  const [left, column_] = split(join.left);
  const [right] = split(join.right);
  const status = join.file_status === null ? ["", "자동 추정"] : FILE[join.file_status] || ["", join.file_status];
  const choices = join.file_status === null ? [["맞아요", "reviewed", "primary"], ["틀려요", "rejected"]]
    : join.file_status === "rejected" ? [["맞아요", "reviewed"]]
      : join.file_status === "reviewed" ? [["틀려요", "rejected"]] : [["맞아요", "reviewed", "primary"], ["틀려요", "rejected"]];
  // The confidence: a meter and its number at the right; the words that say what it counts are its label.
  let match = null;
  if (join.match_ratio !== null) {
    const fillBar = h("i");
    fillBar.style.width = `${Math.min(100, join.match_ratio * 100)}%`;
    const percent = Math.floor(join.match_ratio * 1000) / 10;
    const says = `'${left}'의 ${column_} 중 '${right}'에 있는 비율`;
    match = h("span", { class: "match", title: says },
      h("span", { class: join.match_ratio >= 0.95 ? "meter" : "meter warn", "aria-hidden": "true" }, fillBar),
      h("b", { class: "num" }, `${percent}%`),
      h("span", { class: "sr" }, ` ${says}`));
  }
  return h("div", { class: "item" },
    notes.has(key) && h("div", null, note(key)),
    h("div", { class: "info" },
      h("h3", null, h("span", { class: "nm", title: `${left} → ${right}` }, `${left} → ${right}`),
        h("span", { class: "tech", lang: "en", translate: "no", title: `${join.left} = ${join.right}` }, `${join.left} = ${join.right}`), chip(status),
        pending(join.file_status, join.warehouse_status) && h("span", { class: "chip accent" }, "다음 동기화에 반영")),
      h("p", { class: "def" }, sentence(join.relationship, left, right))),
    (match || choices.length > 0) && h("div", { class: "side" }, match, actions("joins", key, { left: join.left, right: join.right }, choices)));
}

function grains(tables) {
  const shown = allTables ? tables : tables.slice(0, 10);
  return group("표 한 줄의 의미", tables.length, "아직 사람이 확인하지 않은 표입니다.",
    rowsCard(shown.map(grainRow)),
    h("div", { class: "row" },
      tables.length > 10 && btn(allTables ? "접기" : "모두 보기", () => { allTables = !allTables; paint(); },
        { kind: "quiet small", attrs: { "data-key": "all-tables" } }),
      h("p", { class: "help grow" }, "틀린 곳은 기준 파일의 tables 항목에서 고칩니다."), copyPath("path-tables")));
}

// One table: its name, the technical name, what one row of it means, and the number of rows.
const grainRow = (t) => h("div", { class: "item" },
  h("div", { class: "info" },
    h("h3", null, h("span", { class: "nm", title: app.friendly(t.table) }, app.friendly(t.table)),
      h("span", { class: "tech", lang: "en", translate: "no", title: t.table }, t.table)),
    h("p", { class: t.grain ? "def" : "def muted" }, t.grain ? `한 줄의 의미: ${t.grain}` : "한 줄의 의미: 미확인")),
  h("div", { class: "side" }, h("span", { class: "rows num" }, `${num(t.rows)}행`)));

function rules(list) {
  return group("규칙", num(list.length), "AI가 모든 답에서 지키는 문장입니다.",
    h("div", { class: "card pad rules" }, h("ul", null, list.map((text) => h("li", null, text)))),
    h("div", { class: "row" }, h("p", { class: "help grow" }, "기준 파일의 rules 항목에서 고칩니다."), copyPath("path-rules")));
}
