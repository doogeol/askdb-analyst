// Answer evaluation (design §9): cases, runs, the score of each run and the matrix of cases × runs.
// Case, answer and result text come from files and a model: they reach the page as text nodes only.
import { h, fill, icon, btn, busy, callout, codeBlock, confirmDialog, dataTable, emptyState, errorCallout, num,
  openDialog, seconds, skeleton, toast, viewhead, when } from "./ui.js";
import { renderText } from "./markdown.js";

const KINDS = [["sql", "SQL 정답"], ["text", "포함 문구"], ["clarify", "되묻기"], ["manual", "사람 판정"]];
const KIND_NAME = Object.fromEntries(KINDS);
const KIND_HELP = {
  sql: "정답 SQL의 결과와 답의 결과가 같으면 통과합니다.",
  text: "넣은 문구가 답에 모두 있으면 통과합니다. 띄어쓰기와 대소문자는 가리지 않습니다.",
  clarify: "AI가 되묻거나 가정을 밝히면 통과합니다.",
  manual: "실행한 뒤 사람이 기준 답과 비교해 통과·실패를 정합니다.",
};
const COLUMNS = 5, RUNS_SHOWN = 10, PHRASES = 10;

let app, root, column;
let head = null, headFor = "", actions = {};
let data = null, error = null, gold = null, allRuns = false;
let asked = 0, latest = null, timer = null;

export function init(given) {
  app = given;
  column = h("div", { class: "pg-body" });
  root = document.getElementById("v-evals");
  actions = {
    add: btn("문항 추가", () => openCase(null), { glyph: "plus", attrs: { "data-key": "ev-add" } }),
    gold: btn("정답 SQL 확인", (e) => checkGold(e.currentTarget), { attrs: { "data-key": "ev-gold" } }),
    run: btn("평가 실행", () => runAll(), { kind: "primary", attrs: { "data-key": "ev-run" } }),
  };
  const top = reviewTop("정해 둔 질문을 지금 모델로 실행해 답이 맞는지 확인합니다. 대화 목록에는 남지 않습니다.",
    [actions.add, actions.gold, actions.run]);
  root.append(h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "평가 내용" }, h("div", { class: "column" }, top, column)));
}

export function reset() {
  stop();
  asked += 1;
  data = error = gold = null;
  allRuns = false;
  head?.remove();
  head = null;
  headFor = "";
  fill(column);
}

export function enter() {
  load();
}

export function leave() {
  stop();
}

function stop() {
  clearTimeout(timer);
  timer = null;
}

// 정의 검수 | 답변 평가: the two halves of 기준. Like 등록 | 파일 | 비교 of 자료 it stands in the 48 px bar (same component).
const reviewSeg = (given, current) => h("nav", { class: "seg", "aria-label": "기준 화면" },
  [["review", "정의 검수"], ["evals", "답변 평가"]].map(([view, label]) =>
    h("a", { href: given.hashOf(view), "aria-current": view === current ? "page" : null,
      "data-key": `ev-seg-${view}` }, label)));

// The bar of 기준: drawer button and the segment (the title is the page's own block).
export function reviewHead(given, current) {
  const bar = viewhead({ title: "기준", crumbs: ["설정"] });
  if (!given.FEATURES.evals || !given.advanced()) return bar;  // one half left: no segment
  bar.querySelector(".vh-title").replaceWith(reviewSeg(given, current));
  bar.classList.add("seghead");
  return bar;
}

// The page title block of 기준 (design 4.9): title, one sentence, the actions of the half.
export const reviewTop = (sentence, buttons = []) => h("div", { class: "pg-top" },
  h("header", { class: "pagehead" },
    h("div", { class: "pagehead-text" }, h("h1", null, "기준"), h("p", null, sentence)),
    buttons.length > 0 && h("div", { class: "actions" }, buttons)));

// --- loading ------------------------------------------------------------------------------------

// A newer request wins; whoever waits for an older one is given the newer one's outcome.
function load() {
  latest = request(++asked);
  return latest;
}

async function request(order) {
  stop();
  const turn = app.state.turn;
  let found;
  try {
    found = await app.api(`${app.base()}/evals`);
  } catch (failed) {
    if (turn !== app.state.turn) return false;
    if (order !== asked) return latest;
    error = failed;
    paint();
    schedule(3000);
    return false;
  }
  if (turn !== app.state.turn) return false;
  if (order !== asked) return latest;
  const was = data?.running;
  data = found;
  error = null;
  if (was && !data.running) {
    toast(data.runs.find((run) => run.id === was.id)?.cancelled ? "평가를 중지했습니다" : "평가를 마쳤습니다");
  }
  paint();
  schedule(1000);
  return true;
}

function schedule(wait) {
  stop();
  if (data?.running && app.state.view === "evals") timer = setTimeout(load, wait);
}

// --- heading ------------------------------------------------------------------------------------

function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted !== headFor) {
    headFor = wanted;
    const next = reviewHead(app, "evals");
    if (head) head.replaceWith(next);
    else root.prepend(next);
    head = next;
  }
  const syncing = app.state.project?.busy === "sync";
  const sqlCases = data?.cases.some((c) => c.kind === "sql");
  actions.add.disabled = !data;
  if (!actions.gold.hasAttribute("aria-busy")) actions.gold.disabled = !sqlCases || syncing;
  actions.run.disabled = !data?.cases.length || !!data.running || syncing;
  actions.run.title = syncing ? "동기화가 끝나면 시작할 수 있습니다." : data?.running ? "평가 중입니다." : "";
}

// --- the view -----------------------------------------------------------------------------------

export function paint() {
  paintHead();
  const failed = error && [errorCallout(error, "평가 셋을 불러오지 못했습니다."),
    h("div", { class: "row" }, btn("다시 시도", () => load(), { attrs: { "data-key": "ev-retry" } }))];
  if (!data) {
    fill(column, failed || skeleton());
    return;
  }
  fill(column, failed,
    data.running && runningCard(data.running),
    gold && goldResult(),
    !data.cases.length && emptyState({ glyph: "check", title: "평가 문항이 없습니다",
      text: "자주 묻는 질문과 정답을 넣어 두면, 자료나 모델이 바뀌어도 답이 그대로 맞는지 확인할 수 있습니다.",
      actions: btn("문항 추가", () => openCase(null), { kind: "primary", attrs: { "data-key": "ev-first" } }) }),
    data.runs.length > 0 && history(),
    data.cases.length > 0 && matrix());
}

function runningCard(running) {
  const at = Math.min(running.done + 1, running.total);
  return h("div", { class: "callout info ev-running", role: "status" },
    h("span", { class: "spin", "aria-hidden": "true" }),
    h("div", { class: "body" },
      h("p", { class: "head" }, "평가 중"),
      h("p", { class: "ev-now", title: running.question }, `${num(at)} / ${num(running.total)} · 지금: ${running.question}`),
      h("progress", { max: String(running.total), value: String(Math.min(running.done, running.total)),
        "aria-label": `평가 진행 ${at} / ${running.total}` }),
      h("p", { class: "help" }, running.phase === "queued" ? "순서를 기다리는 중입니다." : "답을 만드는 중입니다.")),
    btn("중지", (e) => busy(e.currentTarget, async () => {
      try {
        await app.api(`${app.base()}/evals/runs/cancel`, "POST");
      } catch (failed) {
        app.fail(failed);
      }
      await load();
    }), { glyph: "stop", attrs: { "data-key": "ev-stop" } }));
}

function goldResult() {
  const wrong = gold.filter((record) => !record.passed);
  const close = btn(null, () => { gold = null; paint(); },
    { kind: "quiet iconbtn small", glyph: "x", attrs: { "aria-label": "확인 결과 닫기", "data-key": "ev-gold-close" } });
  return callout(wrong.length ? "crit" : "good",
    wrong.length > 0 && h("ul", null, wrong.map((record) => h("li", null, h("code", { class: "md-code" }, record.id), ` ${record.note}`))),
    { head: `정답 SQL ${num(gold.length)}개 중 ${num(gold.length - wrong.length)}개 통과`, action: close });
}

async function checkGold(button) {
  await busy(button, async () => {
    try {
      gold = (await app.api(`${app.base()}/evals/gold`, "POST")).records;
    } catch (failed) {
      app.fail(failed);
    }
  });
  paint();
}

async function runAll() {
  const count = data.cases.length;
  const time = data.median ? `약 ${seconds(count * data.median)} 걸립니다.` : "걸리는 시간은 아직 알 수 없습니다.";
  const yes = await confirmDialog({ title: "평가 실행", ok: "실행",
    text: `문항 ${num(count)}개를 지금 모델로 실행합니다. ${time}` });
  if (!yes) return;
  try {
    await app.api(`${app.base()}/evals/runs`, "POST");
    gold = null;
  } catch (failed) {
    app.fail(failed);
  }
  await load();
}

// --- score history ------------------------------------------------------------------------------

const counts = (s) => `통과 ${num(s.passed)} · 실패 ${num(s.failed)} · 확인 대기 ${num(s.waiting)} / ${num(s.total)}`;

function bar(score) {
  const parts = [["pass", score.passed], ["fail", score.failed], ["wait", score.waiting]].filter(([, n]) => n > 0);
  return h("span", { class: "ev-bar", role: "img", "aria-label": counts(score) }, parts.map(([kind, n]) => {
    const part = h("i", { class: `ev-${kind}` });
    part.style.flexGrow = String(n);
    return part;
  }));
}

function history() {
  const shown = allRuns ? data.runs : data.runs.slice(0, RUNS_SHOWN);
  return h("section", { class: "group" },
    h("div", { class: "ghead" }, h("h2", null, "점수 기록"),
      h("p", { class: "ev-legend" }, [["pass", "통과"], ["fail", "실패"], ["wait", "확인 대기"]].map(([kind, word]) =>
        h("span", null, h("i", { class: `ev-${kind}`, "aria-hidden": "true" }), word)))),
    h("ul", { class: "ev-runs" }, shown.map((run) => h("li", { "data-run": run.id },
      h("span", { class: "ev-when" }, when(run.started_at)),
      h("span", { class: "ev-who" }, [`askdb ${run.askdb}`, run.backend, run.model,
        run.mode === "text" && "SQL 답변 방식"].filter(Boolean).join(" · "),
      run.cancelled && h("span", { class: "chip warn" }, "중지됨")),
      h("span", { class: "ev-counts" }, counts(run.score)),
      bar(run.score)))),
    data.runs.length > RUNS_SHOWN && h("div", { class: "row" },
      btn(allRuns ? "접기" : `모두 보기 (${num(data.runs.length)})`, () => { allRuns = !allRuns; paint(); },
        { kind: "quiet small", attrs: { "data-key": "ev-all-runs" } })));
}

// --- matrix -------------------------------------------------------------------------------------

const mark = (passed) => (passed === true ? ["pass", "tick", "통과"]
  : passed === false ? ["fail", "x", "실패"] : ["wait", "help", "확인"]);

const shortDate = (iso) => `${iso.slice(5, 7)}.${iso.slice(8, 10)} ${iso.slice(11, 16)}`;

function matrix() {
  const runs = data.runs.slice(0, COLUMNS);
  const worse = (id) => runs.length > 1 && runs[0].results[id] === false && runs[1].results[id] === true;
  const fell = data.cases.filter((c) => worse(c.id)).length;
  const row = (item) => h("tr", null,
    h("th", { scope: "row", class: "ev-case" },
      h("button", { type: "button", class: "ev-q", "data-key": `ev-case-${item.id}`, "aria-haspopup": "dialog",
        title: "문항 수정", onclick: () => openCase(item) }, item.question),
      h("span", { class: "ev-tags" }, h("span", { class: "chip" }, KIND_NAME[item.kind] || item.kind),
        worse(item.id) && h("span", { class: "chip crit" }, icon("warn"), "나빠짐"))),
    runs.map((run) => {
      if (!Object.hasOwn(run.results, item.id)) {
        return h("td", null, h("span", { class: "ev-none", "aria-hidden": "true" }, "–"), h("span", { class: "sr" }, "실행 안 함"));
      }
      const [kind, glyph, word] = mark(run.results[item.id]);
      const said = run.judged.includes(item.id) ? `${word} (사람 판정)` : word;
      return h("td", null, h("button", { type: "button", class: `ev-cell ${kind}`, title: said, "aria-haspopup": "dialog",
        "aria-label": `${item.question} · ${shortDate(run.started_at)} 실행: ${said}`,
        "data-key": `ev-${run.id}-${item.id}`, onclick: () => openCell(run.id, item.id) },
      icon(glyph), word));
    }));
  return h("section", { class: "group" }, h("h2", null, "문항", h("span", { class: "count", "aria-label": `${num(data.cases.length)}개` }, num(data.cases.length))),
    h("p", { class: "help" }, runs.length ? "최근 실행 5개입니다. 칸을 누르면 답과 근거를 봅니다. 질문을 누르면 문항을 고칩니다."
      : "아직 실행한 적이 없습니다. 질문을 누르면 문항을 고칩니다.",
    fell > 0 && ` 직전 실행보다 나빠진 문항이 ${num(fell)}개 있습니다.`),
    h("div", { class: "card tablecard" }, h("div", { class: "tablewrap ev-matrix", tabindex: "0", role: "region",
      "aria-label": "문항별 실행 결과", "data-scroll": "ev-matrix" },
    h("table", null,
      h("thead", null, h("tr", null, h("th", { scope: "col" }, "질문"),
        runs.map((run) => h("th", { scope: "col", title: `${when(run.started_at)} · ${run.model}` }, shortDate(run.started_at))))),
      h("tbody", null, data.cases.map(row))))));
}

// --- one case of one run ------------------------------------------------------------------------

const markdown = () => ({
  codeBlock: (text, { lang }) => codeBlock(text, { lang }),
  htmlPreview: (code) => codeBlock(code, { lang: "html" }),
  deck: (code) => codeBlock(code),
  table: (align, headCells, rows) => h("div", { class: "card tablecard" },
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "표" }, h("table", null,
      h("thead", null, h("tr", null, headCells.map((cell) => h("th", { scope: "col" }, cell)))),
      h("tbody", null, rows.map((row) => h("tr", null, row.map((cell) => h("td", null, cell)))))))),
  openExternal: app.openExternal,
});

const section = (title, ...children) => h("section", { class: "ev-section" }, h("h3", null, title), children);

function rowsOf(title, table, none) {
  if (!table) return section(title, h("p", { class: "help" }, none));
  return section(title, dataTable(table, { label: title, footer: false }),
    h("p", { class: "help num" }, table.total > table.rows.length
      ? `${num(table.total)}${table.truncated ? "+" : ""}행 중 처음 ${num(table.rows.length)}행` : `${num(table.total)}행`));
}

async function openCell(rid, id) {
  let run;
  try {
    run = await app.api(`${app.base()}/evals/runs/${encodeURIComponent(rid)}`);
  } catch (failed) {
    app.fail(failed);
    return;
  }
  const record = run.cases.find((c) => String(c.id) === id);
  if (!record) return;
  const current = data.cases.find((c) => c.id === id);
  const [kind, glyph, word] = mark(record.passed);
  const tone = { pass: "good", fail: "crit", wait: "warn" }[kind];
  let dialog;
  const judge = (passed) => (e) => busy(e.currentTarget, async () => {
    try {
      await app.api(`${app.base()}/evals/runs/${encodeURIComponent(rid)}/cases/${encodeURIComponent(id)}`, "PATCH", { passed });
    } catch (failed) {
      dialog.setError(failed);
      return;
    }
    dialog.close();
    toast(passed ? "통과로 정했습니다" : "실패로 정했습니다");
    await load();
    column.querySelector(`[data-key="${CSS.escape(`ev-${rid}-${id}`)}"]`)?.focus();
  });
  const body = h("div", { class: "ev-detail" },
    h("p", { class: "row" }, h("span", { class: `chip ${tone}` }, icon(glyph), word),
      h("span", { class: "chip" }, KIND_NAME[record.kind] || record.kind),
      record.judged && h("span", { class: "chip" }, "사람 판정"),
      h("span", { class: "help num" }, `${when(run.started_at)} · ${run.model} · ${seconds(record.seconds)} · 쿼리 ${num(record.queries)}개`)),
    section("질문", h("p", { class: "ev-text" }, record.question)),
    record.note && h("p", { class: "help" }, record.note),
    record.error && callout("crit", h("p", { class: "message" }, record.error), { head: "답을 받지 못했습니다." }),
    record.answer && section("답변", h("div", { class: "md" }, renderText(record.answer, markdown()))),
    record.kind === "manual" && section("기준 답",
      h("p", { class: "ev-text" }, current?.reference || "기준 답을 적어 두지 않았습니다.")),
    record.kind === "text" && current?.must_include && section("포함 문구",
      h("p", { class: "row" }, current.must_include.map((phrase) => h("span", { class: "chip" }, phrase)))),
    record.sql && section("SQL", codeBlock(record.sql, { lang: "sql" })),
    record.kind === "sql" && h("div", { class: "ev-compare" },
      rowsOf("정답 결과", record.expected, "정답 SQL 결과가 없습니다."),
      rowsOf("답의 결과", record.got, "답에 조회 결과가 없습니다.")));
  dialog = openDialog({
    title: "문항 결과", body, wide: true,
    footer: [btn("닫기", () => dialog.close(), { attrs: { autofocus: true } }),
      record.kind === "manual" && [btn("실패로", judge(false)), btn("통과로", judge(true), { kind: "primary" })]]
      .flat().filter(Boolean),
  });
}

// --- the case dialog ----------------------------------------------------------------------------

// "평가 문항으로 추가" on an answer: the dialog, prefilled, over the evaluation view.
export async function addCaseFrom({ question = "", sql = "" } = {}) {
  if (!app.FEATURES.evals) return;
  if (app.state.view !== "evals") app.go("evals");
  if (await load()) openCase(null, { question, gold_sql: sql, kind: sql ? "sql" : "manual" });
}

async function save(cases) {
  try {
    const done = await app.api(`${app.base()}/evals`, "PUT", { cases, sha: data.sha });
    Object.assign(data, done);
    gold = null;
  } catch (failed) {
    if (failed.code === "stale") await load();
    throw failed;
  }
  paint();
}

const textarea = (id, value, attrs) => {
  const area = h("textarea", { id, class: "input ev-area", ...attrs });
  area.value = value || "";
  return area;
};

const field = (label, control, ...more) => h("div", { class: "field" },
  h("label", { for: control.id }, label), control, more);

function openCase(item, preset = {}) {
  if (!data) return;
  const start = item || { kind: "sql", ...preset };
  let kind = start.kind, dialog;
  let rows = start.expected_rows || null, rowsFor = (start.gold_sql || "").trim();
  const phrases = [...(start.must_include || [])];

  const question = textarea("ev-question", start.question, { rows: "3", maxlength: "4000", autofocus: true });
  const sql = textarea("ev-sql", start.gold_sql, { rows: "6", maxlength: "20000", spellcheck: "false",
    class: "input ev-area mono", lang: "en", translate: "no" });
  const reference = textarea("ev-reference", start.reference, { rows: "4", maxlength: "20000" });

  const kept = h("p", { class: "help", role: "status" });
  const forget = btn("정답 지우기", () => { rows = null; paintKept(); }, { kind: "quiet small" });
  const preview = h("div", { class: "ev-preview" });
  const stale = () => !!rows && sql.value.trim() !== rowsFor;
  function paintKept() {
    forget.hidden = !rows;
    kept.textContent = !rows ? "저장해 둔 정답이 없습니다. 실행해 보고 확인하면 ‘정답 SQL 확인’에서 이 값과 비교합니다."
      : stale() ? "SQL이 바뀌어 저장해 둔 정답은 지워집니다. 다시 실행해 확인하세요."
        : `저장해 둔 정답 ${num(rows.length)}행`;
  }
  sql.addEventListener("input", () => { fill(preview); paintKept(); });
  const tryIt = btn("실행해 보기", (e) => busy(e.currentTarget, async () => {
    const text = sql.value.trim();
    if (!text) { sql.focus(); return; }
    try {
      const result = await app.query(text);
      if (sql.value.trim() !== text) return;
      fill(preview, dataTable(result, { first: 8, key: "ev-try", label: "정답 SQL 결과" }),
        result.truncated ? h("p", { class: "help" }, "결과가 잘려 정답으로 쓸 수 없습니다.")
          : h("div", { class: "row" }, btn("이 결과를 정답으로", () => {
            rows = result.rows;
            rowsFor = text;
            fill(preview);
            paintKept();
            tryIt.focus();
          }, { kind: "small primary" })));
    } catch (failed) {
      fill(preview, errorCallout(failed, "실행하지 못했습니다."));
    }
  }), { kind: "small" });

  const chips = h("div", { class: "ev-chips" });
  const phrase = h("input", { type: "text", id: "ev-phrase", class: "input", maxlength: "500", autocomplete: "off" });
  function paintChips() {
    fill(chips, phrases.map((text, i) => h("span", { class: "chip edge ev-chip" }, text,
      h("button", { type: "button", class: "chip-x", "aria-label": `${text} 빼기`, onclick: () => {
        phrases.splice(i, 1);
        paintChips();
        phrase.focus();
      } }, icon("x")))));
  }
  const addPhrase = () => {
    const text = phrase.value.trim();
    if (!text) return;
    if (phrases.length >= PHRASES) { dialog.setError(new Error(`포함 문구는 ${PHRASES}개까지입니다.`)); return; }
    if (!phrases.includes(text)) phrases.push(text);
    phrase.value = "";
    paintChips();
  };
  phrase.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    addPhrase();
  });

  const panels = {
    sql: h("div", { class: "stack" }, field("정답 SQL", sql), h("div", { class: "row" }, tryIt, forget), preview, kept),
    text: field("포함 문구", phrase, h("div", { class: "row" }, btn("문구 넣기", addPhrase, { kind: "small" })), chips),
    clarify: null,
    manual: field("기준 답", reference),
  };
  const help = h("p", { class: "help" });
  const choose = (value) => {
    kind = value;
    for (const [name, panel] of Object.entries(panels)) if (panel) panel.hidden = name !== value;
    help.textContent = KIND_HELP[value] || "";
    dialog?.setError(null);
  };
  const types = h("fieldset", { class: "stack" }, h("legend", null, "유형"),
    h("div", { class: "seg" }, KINDS.map(([value, label]) => h("label", null,
      h("input", { type: "radio", name: "ev-kind", value, checked: value === kind, onchange: () => choose(value) }),
      h("span", null, label)))), help);

  const submit = h("button", { type: "submit", class: "btn primary" }, "저장");
  async function onSubmit() {
    if (submit.disabled) return;
    addPhrase();
    const wrong = (message, control) => { dialog.setError(new Error(message)); control.focus(); };
    if (!question.value.trim()) return wrong("질문을 입력하세요.", question);
    if (kind === "sql" && !sql.value.trim()) return wrong("정답 SQL을 입력하세요.", sql);
    if (kind === "text" && !phrases.length) return wrong("포함 문구를 하나 이상 넣으세요.", phrase);
    const next = { ...start, question: question.value.trim(), kind, gold_sql: sql.value.trim(),
      expected_rows: stale() ? null : rows, must_include: phrases, reference: reference.value.trim() };
    delete next.expect;
    for (const [key, value] of Object.entries(next)) {
      if (value === null || value === "" || (key === "must_include" && !value.length)) delete next[key];
    }
    dialog.setError(null);
    await busy(submit, async () => {
      const cases = item && data.cases.some((c) => c.id === item.id)
        ? data.cases.map((c) => (c.id === item.id ? next : c)) : [...data.cases, next];
      try {
        await save(cases);
      } catch (failed) {
        dialog.setError(failed);
        return;
      }
      dialog.close();
      toast(item ? "문항을 고쳤습니다" : "문항을 추가했습니다");
    });
    return undefined;
  }

  const remove = item && btn("삭제", async () => {
    dialog.close();
    const yes = await confirmDialog({ title: "문항 삭제", ok: "삭제", danger: true,
      text: `“${item.question.slice(0, 60)}” 문항을 평가 셋에서 지웁니다. 지난 실행 기록은 남습니다.` });
    if (!yes) return;
    try {
      await save(data.cases.filter((c) => c.id !== item.id));
    } catch (failed) {
      app.fail(failed);
      return;
    }
    toast("문항을 지웠습니다");
  }, { kind: "quiet ev-remove", glyph: "trash" });

  paintKept();
  paintChips();
  choose(kind);
  dialog = openDialog({
    title: item ? "문항 수정" : "문항 추가", wide: true,
    body: h("div", { class: "ev-form" }, field("질문", question), types, panels.sql, panels.text, panels.manual),
    footer: [remove, btn("취소", () => dialog.close()), submit].filter(Boolean),
    onSubmit: () => onSubmit().catch((failed) => dialog.setError(failed)),
  });
}
