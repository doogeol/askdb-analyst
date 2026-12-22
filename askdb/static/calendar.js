// All calendar arithmetic uses local civil days. No UTC conversion of a date-only input.
import { dayOff } from "./holidays.js";
import { draftDialog } from "./draftdialog.js";
import { editSticky, takeDate } from "./stickies.js";
import { h, fill, btn, toast, viewhead, errorCallout } from "./ui.js";

const units = { day: "일", week: "주", month: "월", year: "년" };
const types = { project: "프로젝트", plan: "일정", sticky: "포스트잇", board: "위키 일정", chat: "대화 시작", created: "위키 작성", edited: "위키 수정", updated: "마지막 수정" };
const states = { todo: "예정", active: "진행 중", done: "완료" };
const weeks = [..."월화수목금토일"];
const pad = (n) => String(n).padStart(2, "0");
const iso = (d) => [d.getFullYear(), pad(d.getMonth() + 1), pad(d.getDate())].join("-");
const date = (s) => new Date(s + "T12:00:00");
const shift = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n, 12);
const weekday = (d) => (d.getDay() + 6) % 7;
const monday = (d) => shift(d, -weekday(d));
const first = (d, n = 0) => new Date(d.getFullYear(), d.getMonth() + n, 1, 12);
const month = (d) => d.getFullYear() + "년 " + (d.getMonth() + 1) + "월";
const short = (d) => (d.getMonth() + 1) + "월 " + d.getDate() + "일";
const pretty = (d) => short(d) + " " + weeks[weekday(d)] + "요일";
const range = (n, fn) => Array.from({ length: n }, (_, i) => fn(i));
const cleanDay = (s) => s >= "1900-01-01" && s <= "2100-12-31";
const today = () => iso(new Date());
const projects = () => app.state.status?.projects || [];
const label = (title, field) => h("label", { class: "cal-field" }, title, field);
const line = (...kids) => h("div", { class: "cal-line" }, kids);
const action = (text, fn, attrs, kind = "small") => btn(text, fn, { kind, attrs });
const options = (pairs, value) => pairs.map(([k, v]) => h("option", { value: k, selected: k === value }, v));
const selector = (name, pairs, value, onchange) => h("select", { class: "input", "aria-label": name, onchange }, options(pairs, value));
const filter = (kind) => ["created", "updated", "edited"].includes(kind) ? "wiki" : kind;
const filters = { project: "프로젝트", plan: "일정", sticky: "포스트잇", board: "위키 일정", chat: "대화 시작", wiki: "위키 활동" };
let app, main, side, selected, unit, scope, visible, entries, boards, turn = 0, search, pending, problems, limit, group;

export function init(given) {
  app = given;
  side = h("div", { class: "cal-side" });
  const home = h("div", { class: "cal-home" }, side);
  app.pane("calendar", side, home, { rail: false });
  main = h("div", { class: "cal-main" });
  const scroll = h("div", { class: "scroll cal-scroll", tabindex: "0", role: "region", "aria-label": "달력 내용", "data-keyscroll": "" }, home, main);
  document.getElementById("v-calendar").append(viewhead({ title: "달력", actions: [
    action("새로 고침", () => load(true)), btn("일정 추가", () => edit(), { kind: "primary small", glyph: "plus", attrs: { "data-key": "cal-add" } }),
  ] }), scroll);
  reset();
}
export function reset() {
  leave();
  unit = "month";
  selected = today();
  scope = "";
  visible = new Set(Object.keys(filters));
  search = "";
  entries = [];
  boards = new Map();
  fill(side);
  fill(main);
}
export function paint() {}
export function leave() { turn++; }
export function enter() {
  const jump = takeDate();
  if (jump) {
    scope = search = "";
    unit = "day";
    selected = jump;
    visible.add("sticky");
  }
  controls();
  return load(true);
}

function controls() {
  const which = selector("프로젝트 선택", [["*", "전체 프로젝트"], ...projects().map(p => [p.id, p.name || p.id])],
    scope || app.state.id, (e) => { scope = e.target.value; load(); });
  const field = h("input", { class: "input", type: "search", placeholder: "제목·메모 검색", "aria-label": "달력 검색",
    value: search, oninput: () => { search = field.value; draw(); } });
  const toggles = Object.entries(filters).map(([key, title]) => h("label", { class: "cal-filter", "data-type": key },
    h("input", { type: "checkbox", checked: visible.has(key), onchange: e => {
      if (e.target.checked) visible.add(key);
      else visible.delete(key);
      draw();
    } }), h("span", { class: "cal-dot" }), title));
  fill(side, label("프로젝트", which), field,
    h("details", { class: "cal-options", open: !matchMedia("(max-width: 740px)").matches },
      h("summary", null, "표시 항목"), h("div", { class: "cal-filters" }, toggles)),
    action("프로젝트 기간 추가", () => edit(null, "project"), null, "quiet small"));
}

function period() {
  const d = date(selected), y = d.getFullYear();
  if (unit === "year") return [y + "-01-01", y + "-12-31", y + "년"];
  if (unit === "day") return [selected, selected, y + "년 " + pretty(d)];
  const start = monday(d), end = shift(start, 6);
  if (unit === "week") return [iso(start), iso(end), start.getFullYear() + "년 " + short(start) + " – " +
    (end.getFullYear() === start.getFullYear() ? "" : end.getFullYear() + "년 ") + short(end)];
  const head = monday(first(d));
  const last = shift(first(d, 1), -1);
  return [iso(head), iso(shift(last, 6 - weekday(last))), month(d)];
}

function choose(s, view = unit) {
  if (!cleanDay(s)) return;
  const prior = period()[2];
  group = "";
  selected = s;
  limit = 60;
  if (unit !== view || prior !== period()[2]) {
    unit = view;
    load();
  } else draw();
}

function move(n) {
  const d = date(selected);
  if (unit === "day" || unit === "week") return choose(iso(shift(d, n * (unit === "day" ? 1 : 7))));
  const delta = unit === "year" ? n * 12 : n;
  choose(iso(shift(first(d, delta), Math.min(d.getDate(), shift(first(d, delta + 1), -1).getDate()) - 1)));
}

async function load(fresh = false) {
  const token = ++turn;
  const [start, end] = period();
  const ids = scope === "*" ? projects().map(p => p.id) : [scope || app.state.id];
  if (fresh) boards.clear();
  group = "";
  entries = [];
  pending = true;
  problems = [];
  limit = 60;
  draw();
  // Limit disk readers for an all-project calendar. A late answer never paints the next period.
  let next = 0;
  async function worker() {
    while (next < ids.length && token === turn) {
      const id = ids[next++];
      const base = app.base(id);
      try {
        const data = await app.api(base + "/calendar?start=" + (start < "1900-01-01" ? "1900-01-01" : start)
          + "&end=" + (end > "2100-12-31" ? "2100-12-31" : end));
        if (turn !== token) return;
        for (const item of data.entries) entries.push({ ...item, project: id });
        if (data.truncated) problems.push(app.projectName(id) + "의 기록이 많습니다. 기간을 줄여 보세요.");
        if (ids.length < 5) draw();
        if (!boards.has(id)) {
          const board = await app.api(base + "/wiki/schedule?today=" + today());
          if (turn !== token) return;
          boards.set(id, board);
        }
        const board = boards.get(id);
        if (board.truncated) problems.push(app.projectName(id) + "의 위키 일정 일부만 표시합니다.");
        for (const item of board.items) {
          const a = item.start || item.end, b = item.end || item.start;
          if (a <= end && b >= start) entries.push({ project: id, title: item.title, start: a, end: b, time: "",
            kind: "board", path: item.path, status: item.done ? "done" : "todo" });
        }
      } catch (e) {
        if (turn !== token) return;
        problems.push(app.projectName(id) + " · " + e.message);
      }
    }
  }
  await Promise.all([worker(), worker()]);
  if (turn !== token) return;
  pending = false;
  draw();
}

function toolbar(title) {
  const nav = line(action("‹", () => move(-1), { "aria-label": "이전 기간" }), action("오늘", () => choose(today())),
    action("›", () => move(1), { "aria-label": "다음 기간" }));
  const picker = h("input", { type: "date", class: "input", value: selected, min: "1900-01-01", max: "2100-12-31",
    "aria-label": "날짜로 이동", onchange: e => choose(e.target.value) });
  const modes = h("div", { class: "cal-units", role: "group", "aria-label": "보기 단위" },
    Object.entries(units).map(([k, word]) => action(word, () => choose(selected, k), {
      "aria-pressed": String(unit === k), "data-key": "cal-" + k }, "quiet small")));
  return h("div", { class: "cal-tools" }, h("h2", { "aria-live": "polite" }, title), nav, picker, modes);
}

function entryText(item, s) {
  const clock = s === item.start ? item.time : "";
  return (clock ? clock + " " : "") + item.title;
}
function badge(item, s) {
  return h("span", { class: "cal-badge", "data-paper": item.color, "data-type": filter(item.kind), "data-done": item.status === "done" }, entryText(item, s));
}
function calendarGrid(start, end, byDay) {
  const number = Math.round((date(end) - date(start)) / 86400000) + 1;
  return h("div", { class: "cal-grid", "data-week": unit === "week" },
    weeks.map(w => h("span", { class: "cal-dow" }, w)),
    range(number, i => {
      const d = shift(date(start), i), s = iso(d), items = byDay.get(s) || [];
      const many = unit === "week" ? 8 : 2;
      const off = dayOff(s);
      const str = [pretty(d), off.label, items.length + "건"].filter(Boolean).join(" · ");
      return h("button", { type: "button", class: "cal-cell", disabled: !cleanDay(s),
        "data-holiday": off.label || null, title: off.label || null,
        "data-outside": unit === "month" && s.slice(0, 7) !== selected.slice(0, 7),
        tabindex: s === selected ? 0 : -1, "data-key": "cal-date-" + s, "aria-label": str, "aria-pressed": String(s === selected),
        "aria-current": s === today() ? "date" : null, onclick: () => choose(s),
        onkeydown: e => {
          if (e.altKey || e.metaKey || e.ctrlKey || e.isComposing) return;
          const delta = { ArrowDown: 7, ArrowUp: -7, ArrowRight: 1, ArrowLeft: -1,
            Home: -weekday(d), End: 6 - weekday(d) }[e.key];
          if (delta == null && e.key !== "PageUp" && e.key !== "PageDown") return;
          e.preventDefault();
          if (delta != null) choose(iso(shift(d, delta)));
          else move(e.key === "PageUp" ? -1 : 1);
          main.querySelector('.cal-cell[aria-pressed="true"]')?.focus();
        } },
        h("span", { class: "cal-date" }, String(d.getDate())),
        off.holiday && h("span", { class: "cal-holiday" }, off.holiday),
        items.length > 0 && h("span", { class: "cal-count" }, String(items.length)),
        items.slice(0, many).map(item => badge(item, s)),
        items.length > many && h("span", { class: "cal-more" }, "+" + (items.length - many) + "건"));
    }));
}
function yearGrid(byDay, entries) {
  const year = date(selected).getFullYear();
  return h("div", { class: "cal-year" }, range(12, m => {
    const d = new Date(year, m, 1, 12), end = shift(first(d, 1), -1);
    const count = entries.filter(e => e.start <= iso(end) && e.end >= iso(d)).length;
    const label = (m + 1) + "월";
    const holidays = [];
    const dates = range(end.getDate(), i => {
      const s = iso(shift(d, i)), n = byDay.get(s)?.length || 0, off = dayOff(s);
      const caption = off.label && `${i + 1}일 ${off.label}`;
      if (off.holiday) holidays.push(caption);
      return h("span", { "data-level": n > 4 ? "3" : n > 1 ? "2" : n ? "1" : null, "aria-current": s === today() ? "date" : null,
        "data-holiday": off.label || null, title: caption || null }, String(i + 1));
    });
    return h("button", { class: "cal-month", type: "button", "aria-label": [label + " 보기", count + "건", ...holidays].join(", "),
      "data-key": "cal-month-" + (m + 1), onclick: () => choose(iso(d), "month") },
      h("span", { class: "cal-month-head" }, h("strong", null, label), h("span", null, count + "건")),
      h("span", { class: "cal-mini" }, weeks.map(w => h("span", null, w)), range(weekday(d), () => h("span")), dates),
      holidays.length > 0 && h("span", { class: "cal-year-holidays" }, holidays.join(" · ")));
  }));
}
function sticker(item = null) {
  const id = item?.project || (scope && scope !== "*" ? scope : app.state.id);
  editSticky(app, id, item?.start || selected, item, saved => {
    if (app.state.view !== "calendar") return;
    if (saved.start) {
      selected = saved.start;
      search = "";
      visible.add("sticky");
      controls();
    }
    load();
  });
}
function openItem(item) {
  if (item.kind === "sticky") return sticker(item);
  if (item.id) return edit(item);
  if (item.chat) app.go("ask", item.project, item.chat);
  else if (item.path) app.go("wiki", item.project, { rest: item.path.split("/") });
}
function agenda(all) {
  const off = dayOff(selected);
  const counts = new Map();
  for (const e of all) {
    const kind = filter(e.kind);
    counts.set(kind, (counts.get(kind) || 0) + 1);
  }
  if (!counts.has(group)) group = "";
  const items = group ? all.filter(e => filter(e.kind) === group) : all;
  const chips = counts.size > 1 && h("div", { class: "cal-chips" }, Object.entries(filters)
    .filter(([key]) => counts.has(key)).map(([key, title]) =>
      action(title + " " + counts.get(key), () => { group = group === key ? "" : key; limit = 60; draw(); },
        { "aria-pressed": String(group === key), "data-key": "cal-only-" + key }, "small quiet")));

  return h("section", { class: "cal-agenda" },
    h("div", { class: "cal-caption" }, h("h3", null, pretty(date(selected))), h("span", null, items.length + "건"),
      unit !== "day" && action("하루 보기", () => choose(selected, "day"), null, "small quiet")),
    off.label && h("p", { class: "cal-holiday-note" }, off.holiday && h("span", null, "공휴일"), h("strong", null, off.label)),
    chips,
    items.length === 0 && !pending && !problems.length && h("div", { class: "cal-empty" },
      h("p", null, search || visible.size < Object.keys(filters).length ? "조건에 맞는 항목이 없습니다." : "이날은 일정과 활동이 없습니다."),
      action("이 날짜에 일정 추가", () => edit())),
    items.slice(0, limit).map(item => {
      const when = item.start !== item.end ? item.start + " – " + item.end : "";
      const status = item.status && (item.status !== "done" && item.end < today() ? "기한 지남" : states[item.status]);
      return h("button", { class: "cal-item", "data-paper": item.color, type: "button", "data-type": filter(item.kind),
        "data-done": item.status === "done", disabled: !!item.deleted, onclick: () => openItem(item) },
        h("span", { class: "cal-meta" }, h("span", { class: "cal-dot" }), types[item.kind], item.time && " · " + item.time,
          status && " · " + status), h("strong", null, item.title),
        when && h("span", null, when), item.memo && h("span", { class: "cal-memo" }, item.memo),
        scope === "*" && h("span", null, app.projectName(item.project)));
    }),
    items.length > limit && action("더 보기", () => { limit += 60; draw(); }),
    h("p", { class: "help" }, "대화와 위키 기록을 누르면 원문이 열립니다. 작성 시각을 모르는 노트는 마지막 수정일로 표시합니다."));
}

function draw() {
  const [start, end, title] = period();
  const term = search.trim().toLocaleLowerCase();
  const items = entries.filter(e => visible.has(filter(e.kind)) &&
    (!term || (e.title + " " + (e.memo || "")).toLocaleLowerCase().includes(term)));
  items.sort((a, b) => Number(!a.status) - Number(!b.status) || Number(!a.time) - Number(!b.time) || a.time.localeCompare(b.time) || a.title.localeCompare(b.title, "ko"));
  const byDay = new Map();
  for (const e of items) {
    const last = end < e.end ? end : e.end;
    for (let d = date(start > e.start ? start : e.start); iso(d) <= last; d = shift(d, 1)) {
      const key = iso(d);
      if (!byDay.has(key)) byDay.set(key, []);
      byDay.get(key).push(e);
    }
  }
  const summary = h("div", { class: "cal-status", role: "status" }, h("span", null,
    pending ? "일정과 활동을 불러오는 중…" : "기간 내 " + items.length + "건",
    pending ? null : " · 진행 중 " + items.filter(e => e.status === "active").length + "건",
    pending ? null : " · 완료 " + items.filter(e => e.status === "done").length + "건"),
    btn("포스트잇 추가", () => sticker(), { glyph: "stickies", kind: "small", attrs: { "data-key": "cal-sticky" } }));
  fill(main, toolbar(title), summary, problems.map(text => errorCallout(new Error(text))),
    unit === "year" ? yearGrid(byDay, items) :
      h("div", { class: "cal-body", "data-unit": unit }, unit !== "day" && calendarGrid(start, end, byDay), agenda(byDay.get(selected) || [])));
}

// Manual plans are revision checked. The history never goes through this editor.
function edit(item = null, initialKind = "plan") {
  const id = item?.project || (scope && scope !== "*" ? scope : app.state.id);
  const project = selector("저장할 프로젝트", projects().map(p => [p.id, p.name || p.id]), id, null);
  project.disabled = !!item;
  const title = h("input", { class: "input", name: "title", placeholder: "제목", maxlength: 120, value: item?.title || "", required: true });
  const kind = selector("종류", [["plan", types.plan], ["project", types.project]], item?.kind || initialKind, null);
  const status = selector("진행 상태", Object.entries(states), item?.status || "todo", null);
  const dateField = (name, value) => h("input", { type: "date", name, class: "input", value, min: "1900-01-01", max: "2100-12-31", required: true });
  const start = dateField("start", item?.start || selected), end = dateField("end", item?.end || selected);
  const time = h("input", { class: "input", type: "time", value: item?.time || "", name: "time" });
  const memo = h("textarea", { class: "input", name: "memo", rows: 3, maxlength: 1500 }, item?.memo || "");
  let prior = start.value;
  start.onchange = () => {
    if (end.value === prior || end.value < start.value) end.value = start.value;
    prior = start.value;
  };
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "cal-save" }, "저장");
  const remove = item && btn("삭제", () => {
    if (warning.hidden) { warning.hidden = false; remove.textContent = "삭제 확인"; }
    else submit(true);
  }, { kind: "danger quiet" });
  const warning = h("p", { role: "alert", hidden: true }, "이 일정을 지우려면 삭제 확인을 누르세요.");
  const body = h("div", { class: "cal-form" }, label("제목", title), label("프로젝트", project),
    line(label("종류", kind), label("진행 상태", status)), line(label("시작일", start), label("종료일", end)),
    label("시작 시간 (선택)", time), label("메모", memo),
    h("p", { class: "help" }, "이 프로젝트의 로컬 달력에만 저장됩니다. 프로젝트 백업에 포함됩니다."), warning);
  const snapshot = () => JSON.stringify([title, project, kind, status, start, end, time, memo].map(field => field.value));
  const opened = snapshot();
  const dialog = draftDialog({ title: item ? "일정 편집" : "일정 추가", body, action: remove, submit: ok,
    save: () => submit(false), changed: () => opened !== snapshot() });
  async function submit(deleting) {
    if (ok.disabled) return;
    ok.disabled = dialog.form.inert = true;
    if (remove) remove.disabled = true;
    const ref = item ? { id: item.id, rev: item.rev } : {};
    const data = deleting ? { ...ref, delete: true } : { ...ref, kind: kind.value, status: status.value,
      title: title.value, start: start.value, end: end.value, time: time.value, memo: memo.value };
    try {
      await app.api(app.base(project.value) + "/calendar", "POST", data);
      dialog.close();
      if (app.state.view !== "calendar") return;
      if (!deleting) {
        if (scope !== "*") scope = project.value;
        selected = data.start;
        visible.add(data.kind);
        search = "";
        controls();
      }
      toast(deleting ? "일정을 삭제했습니다." : "일정을 저장했습니다.");
      await load();
    } catch (e) {
      dialog.setError(e);
    } finally {
      ok.disabled = dialog.form.inert = false;
      if (remove) remove.disabled = false;
    }
  }
}
