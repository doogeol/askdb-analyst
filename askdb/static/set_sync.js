// 설정 › 동기화: how many projects sync at once, what waits, and each project's schedule (any number of rows:
// days, a time or an interval, what to read, how). The server merges rows of the same minute into one run
// (design-autosync-v2 §3) and tells the next five runs; this file only edits the rows and sends them.
import { btn, busy, callout, fill, h, openDialog, switchControl, toast } from "./ui.js";

const URL_ = "/api/autosync";
const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const DAY_WORDS = { mon: "월", tue: "화", wed: "수", thu: "목", fri: "금", sat: "토", sun: "일" };
const PRESETS = [["all", "매일", DAYS], ["weekdays", "평일", DAYS.slice(0, 5)], ["weekend", "주말", DAYS.slice(5)], ["custom", "직접 선택", null]];
const KINDS = [["at", "정해진 시각"], ["every", "시간 간격"]];
const SCOPES = [["all", "전체"], ["changed", "바뀐 것만"], ["pick", "자료 선택"]];
const MODES = [["normal", "보통"], ["full", "전체 다시 만들기"]];
const MAX_ENTRIES = 24;
const CHANGED_HELP = "저장소는 바뀐 것만 받아 옵니다. 웹사이트와 메일은 스스로 바뀐 부분만 읽습니다. PC의 폴더는 언제나 읽습니다.";
const MERGE_NOTE = "같은 시각 2건은 하나로 합쳐 실행됩니다";
const MERGE_FULL = "합쳐진 실행은 전체 다시 만들기로 실행됩니다";
const SERVE = (id) => `/api/projects/${encodeURIComponent(id)}`;

const same = (a, b) => a.length === b.length && a.every((d) => b.includes(d));
const presetOf = (days) => (PRESETS.find(([, , set]) => set && days && same(set, days)) || ["custom"])[0];
const ordered = (days) => DAYS.filter((d) => days.includes(d));
const monthDay = (iso) => {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso || "");
  const two = (n) => String(n).padStart(2, "0");
  return `${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`;
};
const clock = (iso) => (monthDay(iso).split(" ")[1] || "");

function field(id, label, control, help) {
  control.id = id;
  if (help) control.setAttribute("aria-describedby", `${id}-help`);
  return h("div", { class: "field" }, h("label", { for: id }, label), control, help && h("p", { class: "help", id: `${id}-help` }, help));
}

function select(key, label, options, value, onchange) {
  return h("select", { "data-key": key, "aria-label": label, onchange: (e) => onchange(e.target.value) },
    options.map(([v, text]) => h("option", { value: v, selected: v === value }, text)));
}

let counter = 0;

// A row as the form edits it: the server's entry plus a client key and what the scope picker shows.
function openRow(entry) {
  const scope = entry.scope;
  return { cid: entry.id || `n${++counter}`, id: entry.legacy ? null : entry.id || null, on: entry.on !== false, kind: entry.kind || "at",
    days: [...(entry.days || DAYS)], at: entry.at || "09:00", hours: entry.hours ?? 3, window: entry.window ? { ...entry.window } : null,
    scope: scope && typeof scope === "object" ? "pick" : scope || "all",
    sources: [...(scope?.sources || [])], categories: [...(scope?.categories || [])], mode: entry.mode || "normal",
    pick: presetOf(entry.days || DAYS) === "custom" };
}

function newRow() {
  return openRow({ on: true, kind: "at", days: DAYS, at: "09:00", scope: "all", mode: "normal" });
}

// What is sent: the shape of design §2, without `next`; a row that was made by the server keeps its id.
function entryOf(row) {
  const at = row.kind === "at";
  return { ...(row.id ? { id: row.id } : {}), on: row.on, kind: row.kind, days: at ? ordered(row.days) : null, at: at ? row.at : null,
    hours: at ? null : Number(row.hours), window: at ? null : row.window ? { ...row.window } : null,
    scope: row.scope === "pick" ? { sources: [...row.sources], categories: [...row.categories] } : row.scope, mode: row.mode };
}

function problemOf(row) {
  if (row.kind === "at") {
    if (!row.days.length) return "요일을 하나 이상 고르세요.";
    return row.at ? "" : "시각을 입력하세요.";
  }
  const hours = Number(row.hours);
  if (!Number.isInteger(hours) || hours < 1 || hours > 168) return "시간은 1에서 168 사이의 정수로 입력하세요.";
  if (row.window && (!row.window.from || !row.window.to || row.window.from === row.window.to)) return "실행 시간대의 시작과 끝은 서로 달라야 합니다.";
  if (row.scope === "pick" && !row.sources.length && !row.categories.length) return "읽을 자료나 분류를 하나 이상 고르세요.";
  return "";
}

const sameMinute = (rows) => {
  const on = rows.filter((r) => r.on && r.kind === "at" && r.at);
  const merged = on.filter((r, i) => on.some((o, j) => j !== i && o.at === r.at && o.days.some((d) => r.days.includes(d))));
  return merged;
};

export function syncCard(app, card) {
  let ws = null, error = "";
  const blocks = new Map();  // project -> the page's state of that project
  let timer = null;

  const queueBox = h("p", { class: "small num as-queue", role: "status", "data-key": "as-queue" });
  const queueList = h("ul", { class: "as-waiting" });
  const projectsBox = h("div", { class: "stack as-projects" });
  const concurrency = h("div", { class: "field" });
  fill(card, h("div", { class: "stack as-card" }, concurrency, queueBox, queueList, projectsBox));

  async function load() {
    try {
      ws = await app.api(URL_);
      error = "";
      const views = await Promise.all(ws.projects.map((p) => app.api(`${SERVE(p.project)}/autosync`).catch(() => null)));
      ws.projects.forEach((p, i) => adopt(p, views[i]));
      for (const id of [...blocks.keys()]) if (!ws.projects.some((p) => p.project === id)) blocks.delete(id);
    } catch (e) { error = e.message || String(e); }
    paint();
  }

  // The server's state of a project; unsaved rows stay while the person is editing.
  function adopt(p, view) {
    const state = blocks.get(p.project) || { id: p.project };
    state.name = p.name || p.project;
    if (view) {
      state.paused = Boolean(view.paused);
      state.catchUp = view.catch_up !== false;
      state.saved = view.entries || p.entries || [];
      state.upcoming = view.upcoming || p.upcoming || [];
      state.running = Boolean(view.running);
      state.history = view.history || [];
    } else {
      state.paused = Boolean(p.paused);
      state.catchUp = state.catchUp ?? true;
      state.saved = p.entries || [];
      state.upcoming = p.upcoming || [];
    }
    if (!state.rows || !isDirty(state)) state.rows = state.saved.map(openRow);
    blocks.set(p.project, state);
  }

  const snapshot = (state) => JSON.stringify(state.rows.map(entryOf));
  const savedSnapshot = (state) => JSON.stringify(state.saved.map((e) => entryOf(openRow(e))));
  const isDirty = (state) => Boolean(state.rows) && snapshot(state) !== savedSnapshot(state);

  async function put(state, rows, paused) {
    return app.api(`${SERVE(state.id)}/autosync`, "PUT", { entries: rows.map(entryOf), paused, catch_up: state.catchUp });
  }

  async function save(state) {
    try {
      const view = await put(state, state.rows, state.paused);
      state.error = "";
      state.rows = null;  // the saved rows now carry their ids: read them back, or they would look unsaved
      adopt({ project: state.id, name: state.name, entries: view.entries, upcoming: view.upcoming }, view);
      toast("자동 동기화 일정을 저장했습니다.");
    } catch (e) { state.error = e.message || String(e); }
    paintProject(state);
  }

  async function pause(state, value) {
    const before = state.paused;
    try {
      const view = await put(state, state.saved.map(openRow), value);
      adopt({ project: state.id, name: state.name, entries: view.entries, upcoming: view.upcoming }, view);
      state.error = "";
    } catch (e) {
      state.paused = before;
      state.error = e.message || String(e);
      paintProject(state);
      throw e;
    }
    paintProject(state);
  }

  async function scopesOf(state) {
    if (state.scopes || state.scopesLoading) return;
    state.scopesLoading = true;
    try {
      const found = await app.api(`${SERVE(state.id)}/categories`);
      state.scopes = { names: found.names || [], categories: found.categories || [] };
    } catch (e) {
      state.scopes = { names: [], categories: [], error: e.message || String(e) };
    }
    state.scopesLoading = false;
    paintProject(state);
  }

  // --- painting ---------------------------------------------------------------------------------

  function paint() {
    if (!ws) {
      fill(concurrency, error ? h("p", { class: "error", role: "alert" }, error) : h("p", { class: "help" }, "불러오는 중"));
      fill(queueBox);
      fill(queueList);
      fill(projectsBox);
      return;
    }
    paintConcurrency();
    paintQueue();
    fill(projectsBox, h("h3", { class: "set-sub" }, "자동 동기화"),
      error && h("p", { class: "error", role: "alert" }, error),
      ws.projects.length ? ws.projects.map((p) => projectBlock(blocks.get(p.project)))
        : h("p", { class: "help" }, "프로젝트가 없습니다."));
  }

  function paintConcurrency() {
    const pick = select("as-concurrency", "동시에 동기화할 프로젝트 수", [1, 2, 3, 4].map((n) => [String(n), `${n}개`]),
      String(ws.concurrency), async (value) => {
        try {
          ws = { ...ws, ...(await app.api(URL_, "PUT", { concurrency: Number(value) })) };
          toast("동시에 동기화할 프로젝트 수를 바꿨습니다.");
        } catch (e) { error = e.message || String(e); }
        paint();
      });
    fill(concurrency, h("label", { for: "as-concurrency" }, "동시에 동기화할 프로젝트 수"), pick,
      h("p", { class: "help", id: "as-concurrency-help" }, "같은 서버에는 한 번에 2건까지만 접속합니다. 메모리가 부족하면 하나씩 실행합니다."));
    pick.id = "as-concurrency";
    pick.setAttribute("aria-describedby", "as-concurrency-help");
  }

  function paintQueue() {
    const running = ws.running || [], waiting = ws.waiting || [];
    const due = waiting.map((w) => w.due).filter(Boolean).sort()[0];
    const parts = [`실행 중 ${running.length}`, `대기 ${waiting.length}`, due && clock(due) && `${clock(due)}에 예약됨`].filter(Boolean);
    queueBox.textContent = parts.join(" · ") + (ws.memory_low ? " · 메모리가 부족해 하나씩 실행합니다" : "");
    fill(queueList, waiting.map((w) => h("li", { class: "small", "data-key": `as-wait-${w.project}` },
      h("b", null, w.name || w.project), h("span", { class: "muted" }, ` · ${w.why || "곧 시작합니다"}`))));
  }

  function projectBlock(state) {
    state.node = state.node || h("section", { class: "card pad stack as-project", "data-key": `as-project-${state.id}` });
    paintProject(state);
    return state.node;
  }

  function paintProject(state) {
    if (!state.node) return;
    const id = state.id, dirty = isDirty(state);
    const bad = state.rows.some((r) => problemOf(r));
    state.saveButton = btn("저장", (e) => busy(e.currentTarget, () => save(state)),
      { kind: dirty ? "primary small" : "small", attrs: { "data-key": `as-save-${id}`, disabled: !dirty || bad ? "" : null } });
    state.noteBox = h("div", { class: "as-merge", "data-key": `as-merge-note-${id}` });
    state.upcomingBox = null;
    const toolbar = h("div", { class: "row wrap as-actions" },
      state.rows.length < MAX_ENTRIES && btn("+ 시각 추가", () => { state.rows.push(newRow()); paintProject(state); },
        { kind: "small", attrs: { "data-key": `as-add-${id}` } }),
      state.copyButton = btn("다른 프로젝트에 복사", () => copyDialog(state), { kind: "small", attrs: { "data-key": `as-copy-${id}` } }),
      state.saveButton);
    fill(state.node,
      h("div", { class: "row wrap as-head" }, h("h4", { class: "grow" }, state.name),
        switchControl({ label: "일시 중지", checked: state.paused, key: `as-pause-${id}`, onchange: (value) => { state.paused = value; return pause(state, value); } })),
      state.rows.length ? state.rows.map((row) => rowView(state, row))
        : h("p", { class: "help" }, "예약된 시각이 없습니다. '+ 시각 추가'로 자동 동기화를 켭니다."),
      state.noteBox, toolbar,
      state.error && callout("crit", h("p", { class: "message" }, state.error), { head: "저장하지 못했습니다." }),
      upcomingView(state, dirty));
    refresh(state);
  }

  // What follows the typing: the note about rows at the same minute and the save button, without a repaint.
  function refresh(state) {
    const dirty = isDirty(state);
    const bad = state.rows.some((r) => problemOf(r));
    if (state.saveButton) {
      state.saveButton.disabled = !dirty || bad;
      state.saveButton.classList.toggle("primary", dirty);
    }
    if (state.copyButton) state.copyButton.disabled = dirty || !state.saved.length || ws.projects.length < 2;
    const merged = sameMinute(state.rows);
    fill(state.noteBox, merged.length ? callout("info", h("p", null,
      merged.some((r) => r.mode === "full") ? `${MERGE_NOTE}. ${MERGE_FULL}.` : MERGE_NOTE)) : null);
  }

  function upcomingView(state, dirty) {
    const items = state.upcoming || [];
    return h("div", { class: "stack as-upcoming", "data-key": `as-upcoming-${state.id}` },
      h("h5", null, "다음 실행 5번"),
      items.length ? h("ol", { class: "small num" }, items.slice(0, 5).map((u) => h("li", null,
        `${monthDay(u.at)}${u.merged > 1 ? ` · ${u.merged}건` : ""}`)))
        : h("p", { class: "help" }, state.paused ? "일시 중지 중입니다." : "예정된 실행이 없습니다."),
      dirty && h("p", { class: "help" }, "저장하면 새 일정으로 바뀝니다."));
  }

  function rowView(state, row) {
    const key = `${state.id}-${row.cid}`;
    const change = (what, repaint = false) => { what(); if (repaint) paintProject(state); else { refreshRow(state, row); refresh(state); } };
    const problem = problemOf(row);
    const at = row.kind === "at";
    const kind = select(`as-kind-${key}`, "종류", KINDS, row.kind, (value) => change(() => {
      row.kind = value;
      if (value === "every" && !row.hours) row.hours = 3;
    }, true));
    const preset = at && select(`as-days-${key}`, "요일", PRESETS.map(([v, t]) => [v, t]), row.pick ? "custom" : presetOf(row.days), (value) => change(() => {
      const found = PRESETS.find(([v]) => v === value);
      row.pick = value === "custom";
      if (found[2]) row.days = [...found[2]];
    }, true));
    const toggles = at && h("div", { class: "row as-days", role: "group", "aria-label": "요일 선택" },
      DAYS.map((d) => h("button", { type: "button", class: "btn small as-day", "aria-pressed": String(row.days.includes(d)),
        "data-key": `as-day-${key}-${d}`, "aria-label": `${DAY_WORDS[d]}요일`,
        onclick: () => change(() => {
          row.days = row.days.includes(d) ? row.days.filter((x) => x !== d) : [...row.days, d];
          row.pick = true;
        }, true) }, DAY_WORDS[d])));
    const time = at && h("input", { type: "time", class: "input", value: row.at, "data-key": `as-at-${key}`, "aria-label": "시각",
      oninput: (e) => change(() => { row.at = e.target.value; }) });
    const hours = !at && h("input", { type: "number", class: "input", min: "1", max: "168", step: "1", value: String(row.hours),
      "data-key": `as-hours-${key}`, "aria-label": "시간 (1–168)", oninput: (e) => change(() => { row.hours = e.target.value; }) });
    const limit = !at && switchControl({ label: "실행 시간대 제한", checked: Boolean(row.window), key: `as-limit-${key}`,
      onchange: (value) => change(() => { row.window = value ? { from: "09:00", to: "18:00" } : null; }, true) });
    const range = !at && row.window && h("div", { class: "row wrap" },
      field(`as-from-${key}`, "부터", h("input", { type: "time", class: "input", value: row.window.from, "data-key": `as-from-${key}`,
        oninput: (e) => change(() => { row.window.from = e.target.value; }) })),
      field(`as-to-${key}`, "까지", h("input", { type: "time", class: "input", value: row.window.to, "data-key": `as-to-${key}`,
        oninput: (e) => change(() => { row.window.to = e.target.value; }) })));
    const scope = select(`as-scope-${key}`, "범위", SCOPES, row.scope, (value) => change(() => {
      row.scope = value;
      if (value === "pick") scopesOf(state);
    }, true));
    const mode = select(`as-mode-${key}`, "방식", MODES, row.mode, (value) => change(() => { row.mode = value; }));
    if (row.scope === "pick") scopesOf(state);
    state.problems = state.problems || new Map();
    const note = h("p", { class: "error as-problem", role: "alert", hidden: problem ? null : "" }, problem);
    state.problems.set(row.cid, note);
    return h("div", { class: `as-row${row.on ? "" : " off"}`, "data-key": `as-row-${key}` },
      h("div", { class: "row wrap as-line" },
        field(`as-kind-${key}`, "종류", kind),
        at && field(`as-days-${key}`, "요일", preset),
        at && field(`as-at-${key}`, "시각", time),
        !at && field(`as-hours-${key}`, "시간마다 (1–168)", hours),
        field(`as-scope-${key}`, "범위", scope),
        field(`as-mode-${key}`, "방식", mode)),
      toggles, limit, range,
      row.scope === "changed" && h("p", { class: "help" }, CHANGED_HELP),
      row.scope === "pick" && scopePicker(state, row, key),
      h("div", { class: "row wrap as-rowfoot" },
        switchControl({ label: "사용", checked: row.on, key: `as-on-${key}`, onchange: (value) => change(() => { row.on = value; }, true) }),
        btn("삭제", () => { state.rows = state.rows.filter((r) => r !== row); paintProject(state); },
          { kind: "quiet small", attrs: { "data-key": `as-del-${key}`, "aria-label": "이 시각 삭제" } })),
      note);
  }

  function refreshRow(state, row) {
    const note = state.problems?.get(row.cid);
    if (!note) return;
    const text = problemOf(row);
    note.textContent = text;
    note.hidden = !text;
  }

  function scopePicker(state, row, key) {
    const scopes = state.scopes;
    const box = h("fieldset", { class: "as-pick", "data-key": `as-scope-pick-${key}` }, h("legend", null, "읽을 자료와 분류"));
    if (!scopes) { box.append(h("p", { class: "help" }, "불러오는 중")); return box; }
    if (scopes.error) { box.append(h("p", { class: "error", role: "alert" }, scopes.error)); return box; }
    const choose = (list, value) => (on) => change(list, value, on);
    const change = (list, value, on) => {
      row[list] = on ? [...row[list].filter((x) => x !== value), value] : row[list].filter((x) => x !== value);

      refreshRow(state, row);
      refresh(state);
    };
    const check = (list, value, text) => h("label", { class: "check" }, h("input", { type: "checkbox", checked: row[list].includes(value),
      "data-key": `as-pick-${key}-${list}-${value}`, onchange: (e) => choose(list, value)(e.target.checked) }), h("span", null, text));
    if (!scopes.names.length && !scopes.categories.length) box.append(h("p", { class: "help" }, "이 프로젝트에는 자료가 없습니다."));
    if (scopes.categories.length) box.append(h("p", { class: "small muted" }, "분류"), scopes.categories.map((c) => check("categories", c.id, c.path || c.name)));
    if (scopes.names.length) box.append(h("p", { class: "small muted" }, "자료"), scopes.names.map((n) => check("sources", n, n)));
    return box;
  }

  // --- copy ----------------------------------------------------------------------------------------

  function copyDialog(state) {
    const others = ws.projects.filter((p) => p.project !== state.id);
    const chosen = new Set();
    let replace = false, result = null, widen = false;
    const list = h("div", { class: "stack as-targets" });
    const resultBox = h("div", { class: "stack", role: "status" });
    const go = btn("복사", null, { kind: "primary", attrs: { type: "submit", "data-key": `as-copy-go-${state.id}` } });
    const paintList = () => {
      go.disabled = !chosen.size;
      fill(list,
        h("fieldset", { class: "as-pick" }, h("legend", null, "복사할 프로젝트"), others.map((p) => h("label", { class: "check" },
          h("input", { type: "checkbox", checked: chosen.has(p.project), "data-key": `as-copy-to-${p.project}`,
            onchange: (e) => { if (e.target.checked) chosen.add(p.project); else chosen.delete(p.project); go.disabled = !chosen.size; } }),
          h("span", null, p.name || p.project)))),
        h("fieldset", { class: "as-pick" }, h("legend", null, "받는 프로젝트의 기존 일정"),
          h("label", { class: "check" }, h("input", { type: "radio", name: "as-copy-how", checked: !replace, "data-key": "as-copy-add",
            onchange: () => { replace = false; } }), h("span", null, "더하기")),
          h("label", { class: "check" }, h("input", { type: "radio", name: "as-copy-how", checked: replace, "data-key": "as-copy-replace",
            onchange: () => { replace = true; } }), h("span", null, "바꾸기"))));
    };
    const run = async (wide) => {
      widen = wide;
      try {
        result = await app.api(`${URL_}/copy`, "POST", { from: state.id, to: [...chosen], entries: null, replace, widen });
      } catch (e) {
        dialog.setError(e);
        return;
      }
      dialog.setError(null);
      const failed = result.results.filter((r) => !r.ok);
      const lacking = failed.filter((r) => /없는/.test(r.error || ""));
      fill(resultBox, result.results.map((r) => h("p", { class: `small ${r.ok ? "" : "error"}` },
        `${(ws.projects.find((p) => p.project === r.project) || {}).name || r.project}: ${r.ok ? "복사했습니다" : r.error}`)),
      lacking.length && !widen && callout("info", h("p", null, "범위로 고른 자료나 분류가 받는 프로젝트에 없습니다. 그 예약은 범위를 '전체'로 바꿔 복사할 수 있습니다."),
        { action: btn("범위를 전체로 바꿔 복사", (e) => busy(e.currentTarget, () => run(true)), { kind: "small", attrs: { "data-key": "as-copy-widen" } }) }));
      await load();
    };
    const dialog = openDialog({
      title: "다른 프로젝트에 복사",
      body: [h("p", { class: "help" }, `${state.name}의 저장된 시각 ${state.saved.length}건을 복사합니다.`), list, resultBox],
      footer: [btn("닫기", () => dialog.close()), go],
      onSubmit: () => { if (chosen.size) busy(go, () => run(false)); },
    });
    paintList();
  }

  load();
  const tick = () => { if (app.state.view === "settings" && !document.hidden && ![...blocks.values()].some(isDirty)) load(); };
  timer = setInterval(tick, 30000);
  return { load, stop: () => clearInterval(timer) };
}
