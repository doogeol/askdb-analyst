// Each metric and its destination use the current project. Display names are never put in a query or CSV.
import { h, fill, btn, busy, bytes, num, toast, viewhead, downloadCsv, errorCallout, confirmDialog, skeleton } from "./ui.js";
import { openDue } from "./wikidue.js";
import { openGraph } from "./wikigraph.js";
import { openSchedule } from "./wikischedule.js";
import { takeJump } from "./statsnav.js";
import { PRIVACY } from "./statssettings.js";
import { autoChart } from "./visuals.js";

const tabs = { summary: "요약", speed: "속도", wiki: "위키", sources: "자료", usage: "AI 사용", timeline: "활동" };
const actors = { me: "나", job: "AI 작업", auto: "자동", peer: "다른 PC" };
const kinds = {
  "ask.done": "질문", "chat.new": "대화 만들기", "chat.move": "대화 이동", "chat.rename": "대화 이름 변경", "chat.del": "대화 삭제",
  "wiki.new": "노트 만들기", "wiki.save": "노트 수정", "wiki.move": "노트 이동", "wiki.rename": "노트 이름 변경",
  "wiki.del": "노트 삭제", "wiki.check": "노트 점검", "wiki.status": "노트 상태 변경",
  "job.start": "AI 작업 시작", "job.done": "AI 작업 완료", "sched.done": "예약 작업", "report.done": "보고서 만들기",
  "sync.done": "동기화", "sync.src": "자료 동기화", "use.src": "답에서 자료 인용", "share.on": "공유 시작", "share.off": "공유 종료",
  "dash.new": "대시보드 만들기", "dash.save": "대시보드 수정", "dash.refresh": "대시보드 갱신",
};
const results = { ok: "성공", error: "실패", stopped: "중단", limit: "한도", partial: "일부 완료", nothing: "변화 없음",
  yielded: "양보", interrupted: "중단", missed: "놓침", blocked: "실행 보류" };
const phases = {
  queue: ["차례 대기", "동시에 실행하는 질문 수를 확인하세요.", "대화"],
  find: ["자료 찾기", "자료 범위를 좁히거나 검색 색인을 확인하세요.", "의미 검색"],
  connect: ["연결 준비", "연결 상태를 확인하고 이어서 질문해 보세요.", "AI 연결"],
  first: ["첫 응답 대기", "짧은 질문으로 연결을 시험해 보세요.", "AI 연결"],
  model: ["답변 생성", "원하는 답의 길이를 정하거나 더 빠른 모델을 선택하세요.", "AI 연결"],
  tool: ["도구 실행", "자료 범위를 줄이고 필요한 도구만 켜세요.", "외부 도구"],
  lang: ["언어 점검", "답변 언어와 점검 설정을 확인하세요.", "답변"],
  cite: ["근거 정리", "필요한 근거의 수와 범위를 좁혀 질문해 보세요.", "답변"],
  save: ["저장", "저장 위치와 디스크 여유 공간을 확인하세요.", "저장 위치"],
};
let app, content, scroll, controls, period, filters, tab, jump, timer, turn = 0;
const all = () => ({ area: "", scope: "", actor: "", kind: "", nested: "1", offset: 0 });
const row = (...nodes) => h("div", { class: "st-row" }, nodes);
const help = (...text) => h("p", { class: "help" }, text);
const card = (title, ...children) => h("section", { class: "card pad st-block" }, h("h2", { class: "section-title" }, title), children);
const small = (label, onclick, attrs) => btn(label, onclick, { kind: "small", attrs });
const go = (name) => () => app.go(name);
const jobs = (id) => app.go("agent", app.state.id, { tab: "jobs", job: id });
const open = (path) => app.go("wiki", app.state.id, { rest: path.split("/") });
const due = () => openDue(app, { open, changed: () => { app.wikiChanged(); load(true); } }).catch(app.fail);
const setting = (title) => async () => {
  const page = (await import("./settings.js")).destinations().find((entry) => entry.title === title);
  if (page) page.open();
  else app.go("settings");
};
const stamp = (iso) => iso ? iso.slice(0, 16).replace("T", " ") : "—";
const duration = (ms) => ms == null ? "—" : ms < 1000 ? `${num(ms)}ms` : `${num(ms / 1000, 1)}초`;
const ratio = (n, total) => total >= 5 ? `${num(n * 100 / total, 1)}%` : "—";
const count = (n) => n == null ? "—" : num(n);
const bar = (n, max, label) => h("progress", { max: Math.max(1, max), value: n, "aria-label": label });
const grid = (...items) => h("div", { class: "st-grid" }, items);
const metric = (label, value, hint) => h("div", { class: "st-metric" }, h("span", null, label),
  h("strong", { class: "num" }, value), hint && help(hint));
function table(title, headers, rows) {
  return h("div", { class: "st-table", tabindex: "0", role: "region", "aria-label": title },
    h("table", { "aria-label": title }, h("thead", null, h("tr", null, headers.map((key) => h("th", { scope: "col" }, key)))),
      h("tbody", null, rows.map((cells) => h("tr", null, cells.map((value) => h("td", null, value)))))));
}
function select(label, key, value, entries, change) {
  return h("label", { class: "st-field" }, label, h("select", { class: "input", "aria-label": label, "data-key": key,
    onchange: (e) => change(e.target.value) }, entries.map(([id, title]) => h("option", { value: id, selected: id === value }, title))));
}
function show(name) {
  jump = null;
  tab = name;
  scroll.scrollTop = 0;
  load();
}
function dates(next) {
  period = next;
  filters.offset = 0;
  load();
}
function dateControls(data) {
  const from = h("input", { type: "date", class: "input", "aria-label": "시작일", max: data.today, value: data.from, required: true });
  const to = h("input", { type: "date", class: "input", "aria-label": "종료일", max: data.today, value: data.to, required: true });
  const apply = (e) => {
    e.preventDefault();
    if (from.value > to.value) { toast("시작일이 종료일보다 늦습니다."); from.focus(); return; }
    dates({ from: from.value, to: to.value });
  };
  return [row([1, 7, 30, 90].map((n) => small(n === 1 ? "오늘" : `${n}일`, () => dates({ days: String(n) }),
    { "aria-pressed": String(period.days === String(n)), "data-key": `st-period-${n}` })),
  h("details", { class: "st-range", open: !period.days }, h("summary", null, "직접 선택"),
    h("form", { class: "st-row", onsubmit: apply }, from, "–", to, h("button", { class: "btn small", type: "submit" }, "적용"))),
  help(`${data.from} – ${data.to}`))];
}

export function init(given) {
  app = given;
  const nav = h("nav", { class: "st-tabs", "aria-label": "통계 화면" },
    Object.entries(tabs).map(([name, title]) => small(title, () => show(name), { "data-key": `st-tab-${name}` })));
  const home = h("div", null, nav);
  app.pane?.("stats", nav, home, { rail: false });
  content = h("div", { class: "st-block" });
  controls = h("div", { class: "st-block" });
  scroll = h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "통계 내용" },
    h("div", { class: "column st-wrap" }, home, controls, content));
  document.getElementById("v-stats").append(viewhead({ title: "통계", actions: [
    small("기록 설정", setting("통계 기록")), small("새로 고침", () => load(true))] }), scroll);
  reset();
}
export function reset() {
  leave();
  tab = "summary";
  period = { days: "7" };
  filters = all();
  jump = null;
  fill(content);
  fill(controls);
}
export function leave() { turn++; clearTimeout(timer); observer?.disconnect(); }
export function paint() {}
export function enter() {
  jump = takeJump(app.state.id);
  if (jump) { tab = "timeline"; filters = { ...all(), area: jump.area }; }
  scroll.scrollTop = 0;
  return load();
}
function refresh() {
  if (document.hidden || content.contains(document.activeElement) || controls.contains(document.activeElement)
      || content.querySelector("details[open]")) timer = setTimeout(refresh, 60000);
  else load(false, true);
}
async function load(force = false, quiet = false) {
  clearTimeout(timer);
  const mine = ++turn, base = app.base();
  const valid = () => mine === turn && base === app.base();
  observer?.disconnect();
  for (const item of document.querySelectorAll(".st-tabs [data-key]")) {
    if (item.dataset.key === `st-tab-${tab}`) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  if (!quiet) fill(content, skeleton());
  try {
    const args = { ...period, ...(tab === "timeline" ? filters : {}), ...(force ? { refresh: "1" } : {}) };
    const data = await app.api(`${base}/stats/${tab}?${new URLSearchParams(args)}`);
    if (!valid()) return;
    if (jump && tab === "timeline") {
      const match = Object.entries(data.targets).find(([key, t]) => t.area === jump.area && (t.path || key) === jump.value);
      jump = null;
      if (match) { filters.scope = match[0]; return load(); }
      toast("현재 목록에서 찾지 못해 전체 범위를 표시합니다.");
    }
    fill(controls, tab !== "wiki" && dateControls(data));
    fill(content, data.enabled === false && card("통계 기록이 꺼져 있습니다", help("이전 기록과 위키·자료의 현재 상태는 계속 볼 수 있습니다."),
      row(small("기록 설정 열기", setting("통계 기록")))),
    ({ summary, speed, usage, wiki, sources, timeline })[tab](data), help(PRIVACY));
  } catch (error) {
    if (valid()) fill(content, errorCallout(error), row(small("다시 시도", () => load(true)),
      small("최근 7일로 보기", () => { filters = all(); dates({ days: "7" }); })));
  } finally {
    if (valid()) timer = setTimeout(refresh, 60000);
  }
}

// Use the same series, colours and keyboard controls as answer charts.
let observer;
function trend(data) {
  const start = Date.parse(data.from), length = 1 + (Date.parse(data.to) - start) / 86400000;
  const step = Math.ceil(length / 60);
  const rows = [];
  for (let i = 0; i < length; i++) {
    const day = new Date(start + i * 86400000).toISOString().slice(0, 10);
    if (!(i % step)) rows.push([day, 0]);
    rows[rows.length - 1][1] += data.days[day] || 0;
  }
  const spec = autoChart({ columns: ["날짜", "활동"], rows });
  const chart = h("figure", { class: "chart" });
  observer?.disconnect();
  if (spec && window.drawChart) {
    let width = -1;
    observer = new ResizeObserver(() => requestAnimationFrame(() => {
      if (!chart.isConnected || !chart.clientWidth || chart.clientWidth === width) return;
      width = chart.clientWidth;
      window.drawChart(chart, document.getElementById("tip"), spec, { table: true, maxHeight: 240 });
    }));
    observer.observe(chart);
  } else chart.append(table("활동 추이", ["날짜", "활동 수"], rows));
  return [step > 1 && help(`${step}일씩 묶어 각 구간의 시작일로 표시합니다.`), chart];
}
function heatmap(hours) {
  const max = Math.max(...hours.flat(), 1);
  const days = ["월", "화", "수", "목", "금", "토", "일"];
  return table("요일과 시간대별 활동", ["요일", ...hours[0].map((_, i) => i)],
    hours.map((values, i) => [days[i], ...values.map((n, hour) => h("span", { "data-heat": Math.ceil(4 * n / max),
      title: `${days[i]}요일 ${hour}시 · ${num(n)}건` }, n || "·"))]));
}
function bottleneck(values) {
  return Object.keys(phases).filter((key) => values[key]).sort((a, b) => values[b] - values[a])[0];
}
async function saveNote(e) {
  const base = app.base(), dates = { ...period }, button = e.currentTarget;
  if (!await confirmDialog({ title: "통계 요약 저장", text: "선택한 기간의 합계와 현재 상태를 위키에 새 노트로 저장할까요? 이름과 활동 목록은 제외합니다.", ok: "노트 만들기" })
      || base !== app.base()) return;
  busy(button, async () => {
    const reply = await app.api(`${base}/stats/note`, "POST", dates);
    if (base === app.base()) { app.wikiChanged(); open(reply.path); }
  }).catch(app.fail);
}
function summary(data) {
  const { now, previous, wiki } = data;
  const compare = (key) => {
    const diff = now[key] - previous[key];
    return `직전 기간 대비 ${diff > 0 ? "+" : ""}${num(diff)}`;
  };
  const checks = [
    [wiki.overdue, "기한 지난 노트", due], [wiki.ai_drafts, "2주 넘은 AI 초안", go("wiki")],
    [data.sync_failed, "마지막 동기화 실패", go("sources")], [data.auto_paused, "멈춘 자동 동기화", go("sources")],
    [data.paused, "멈춘 예약 작업", () => jobs()], [data.waiting, "확인할 AI 결과", go("wiki")],
    [data.skipped, "건너뛴 파일", () => show("sources")], [now.job_errors, "작업 실패·보류", () => jobs()],
  ].filter(([n]) => n);
  const slow = bottleneck(now.phases);
  const csv = () => downloadCsv({ columns: ["항목", "선택 기간", "직전 기간"],
    rows: Object.entries({ questions: "질문", activity: "활동", mean: "평균 응답(ms)", median: "중앙값(ms)", p90: "느린 응답(ms)",
      tokens: "토큰", calls: "호출", failures: "오류", stopped: "중단", limits: "한도", refresh: "갱신" })
      .map(([key, title]) => [title, now[key], previous[key]]) }, `통계 ${data.from}~${data.to}`);
  return [grid(metric("질문", num(now.questions), compare("questions")), metric("보통 답변 시간", duration(now.median),
    now.samples < 5 ? "성공한 질문 5개부터 계산" : `느릴 때 ${duration(now.p90)}`),
  metric("AI 호출", num(now.calls), compare("calls")), metric("전체 활동", num(now.activity), compare("activity"))),
  card("살펴볼 것", checks.length ? row(checks.map(([n, label, run]) => small(n === true ? label : `${label} ${num(n)}건`, run)))
    : help("지금 손볼 것이 없습니다."),
  slow && row(h("p", null, `가장 오래 걸린 단계는 ‘${phases[slow][0]}’입니다. ${phases[slow][1]}`), small("속도 보기", () => show("speed")))),
  !now.activity ? card("아직 활동이 없습니다", help("질문을 하거나 노트를 수정하면 날짜별 기록이 여기에 나타납니다."))
    : [card("활동 추이", trend(data), row(small("활동 보기", () => show("timeline")))),
      card("요일과 시간대별 활동", help("이 PC의 시각 기준입니다. 색이 진할수록 활동이 많습니다."),
        h("div", { class: "st-heat" }, heatmap(data.hours)))],
  card("대시보드", row(`현재 ${num(data.boards)}개 · 카드 ${num(data.cards)}개 · 기간 중 갱신 ${num(now.refresh)}회`,
    small("대시보드 열기", go("dash")))),
  row(small("요약 CSV", csv), small("노트로 저장", saveNote))];
}
function noQuestions() {
  return card("이 기간에는 질문이 없습니다", row(small("30일로 보기", () => dates({ days: "30" })), small("질문하기", go("ask"))));
}
function speed({ now, slow }) {
  if (!now.questions) return noQuestions();
  const key = bottleneck(now.phases);
  return [grid(metric("평균", duration(now.mean)), metric("중앙값", duration(now.median)), metric("느릴 때 (상위 10%)", duration(now.p90)),
    metric("성공한 질문", num(now.samples))),
  now.samples < 5 && help("성공한 질문이 5개 미만이라 중앙값과 비율을 계산하지 않습니다."),
  key && card(`가장 긴 단계 · ${phases[key][0]}`, row(phases[key][1], small(`${phases[key][2]} 설정`, setting(phases[key][2]))),
    table("단계별 소요 시간", ["단계", "합계", "시간 비중"], Object.entries(phases).map(([name, [label]]) => {
      const ms = now.phases[name] || 0;
      return [label, duration(ms), now.samples >= 5 ? row(bar(ms, now.duration, label), ratio(ms, now.duration)) : "—"];
    }))),
  card("느린 질문", help("시간이 오래 걸린 순서로 10개까지 표시합니다. 단계별 시간은 성공한 질문 기준입니다."),
    table("느린 질문", ["시각", "대화", "총 시간", "가장 긴 단계"], slow.map((item) => [stamp(item.at),
      item.cid ? small(item.title, () => app.openChat(item.cid)) : "지워진 대화", duration(item.ms),
      phases[bottleneck(item.phases)]?.[0] || "—"])))];
}
function usage({ now, groups, apps, limit, today_calls: calls }) {
  return [card("이 PC의 요청 한도", help("모든 프로젝트의 예약 작업과 앱 연결 기준입니다. 서비스 요금제의 남은 한도는 알 수 없습니다."),
    row(`오늘 예약 작업 ${num(calls)} / ${num(limit)}회`, bar(calls, limit, "예약 작업 하루 한도"), small("예약 작업", () => jobs())),
    apps.length > 0 && table("앱의 추가 사용 한도", ["앱 연결", "지난 1시간", "지난 24시간", "24시간 전체 요청"],
      apps.map((a, i) => [`연결 ${i + 1}`, `${a.hour} / ${a.caps.hour}`, `${a.day} / ${a.caps.day}`, num(a.total)])),
    row(small("AI 연결 설정", setting("AI 연결")))),
  !now.questions ? noQuestions() : [grid(metric("모델 호출", num(now.calls)), metric("토큰", num(now.tokens)),
    metric("오류", num(now.failures), ratio(now.failures, now.questions)), metric("중단", num(now.stopped), ratio(now.stopped, now.questions))),
  card(`한도 알림 ${num(now.limits)}회`, help("연결과 모델은 이 기간 안에서만 번호로 구분합니다. 질문이 5개 미만이면 비율을 표시하지 않습니다."),
    table("연결과 모델별 사용", ["연결", "모델", "질문", "모델 호출", "토큰", "오류", "평균 시간"],
      groups.map((g) => [count(g.connection), count(g.model), num(g.questions), num(g.calls), num(g.tokens), num(g.failures), duration(g.mean)])))]];
}
function wiki({ wiki: w, today }) {
  if (!w.pages) return card("아직 노트가 없습니다", help("노트를 쓰면 점검할 노트와 링크 상태가 여기에 나옵니다."), row(small("위키 열기", go("wiki"))));
  return [grid(metric("전체 노트", num(w.pages)), metric("확정", num(w.reviewed)), metric("초안", num(w.drafts)), metric("원본이 바뀐 확정 문서", num(w.stale))),
    card("지금 점검할 노트", h("p", null, `기한 지남 ${num(w.overdue)}개 · 기한 임박 ${num(w.soon)}개 · 오래된 노트 ${num(w.old)}개`),
      help(`AI가 쓴 초안 중 ${num(w.ai_drafts)}개가 2주 넘게 확정되지 않았습니다.`),
      row(small("점검할 노트 열기", due), small("일정 모아보기", () => openSchedule(app, { open, today }).catch(app.fail)), small("위키 열기", go("wiki")))),
    card("노트 사이 연결", `고립 노트 ${num(w.orphans)}개 · 없는 노트를 가리키는 링크 ${num(w.missing)}개`,
      help("관련 노트에 [[노트 이름]]을 적어 연결하거나, 잘못된 이름을 수정하세요.", w.cut && " 그래프에 표시된 링크만 집계했습니다."),
      row(small("링크 그래프 열기", () => openGraph(app, { open })))),
    w.topics.length > 0 && card("태그별 노트 수", table("태그", ["태그", "노트", "분포"], w.topics.map(([tag, n]) => [tag, num(n), bar(n, w.pages, tag)])))];
}
function sources({ sources, sync, incomplete, available, reasons }) {
  const n = sync?.n || {};
  const skip = () => {
    app.go("sources");
    let attempts = 0;
    const reveal = () => {
      const summary = document.querySelector('#v-sources [data-key="skipped"]');
      if (summary) { summary.parentElement.open = true; summary.focus(); summary.scrollIntoView({ block: "center" }); }
      else if (++attempts < 20) setTimeout(reveal, 100);
    };
    setTimeout(reveal, 100);
  };
  return [card("마지막 동기화", sync ? `${stamp(sync.at)} · ${results[sync.r] || "—"} · ${duration(sync.d)}` :
    available ? "선택한 기간의 동기화 기록이 없습니다." : "아직 동기화한 적이 없습니다.",
  n.files_total && grid(metric("읽은 파일", `${num(n.files_read || 0)} / ${num(n.files_total)}`, ratio(n.files_read || 0, n.files_total)),
    metric("건너뜀", num(n.skipped || 0)), metric("읽은 크기", bytes(n.bytes_read || 0))),
  row(small("자료 열기", go("sources")), reasons.length > 0 && small("건너뜀 목록", skip), small("그림 읽기 설정", setting("그림 읽기")))),
  reasons.length > 0 && card("가져오지 못한 이유", row(reasons.slice(0, 5).map(([reason, value]) => h("span", null, `${reason} ${num(value)}건`)))),
  card("자료별 현황", help("현재 저장된 자료와 선택한 기간 안의 마지막 동기화·인용 횟수입니다.", incomplete && " 일부 항목을 불러오지 못했습니다."),
    sources.length ? table("자료별 사용", ["자료", "문서", "크기", "그림", "표", "건너뜀", "인용", "동기화", "결과"],
      sources.map((s) => [s.name, count(s.files), s.size == null ? "—" : bytes(s.size), count(s.images), count(s.tables), count(s.skipped), count(s.used),
        stamp(s.at), results[s.status] || "—"])) : help("등록한 자료가 없습니다."))];
}

function activityLine(item, target) {
  const buttons = [];
  const label = item.k === "wiki.status" && ["accept", "review", "keep"].includes(item.w) ? "노트 확정"
    : item.k === "wiki.new" && ["auto", "job"].includes(item.a) ? "AI 초안" : kinds[item.k];
  if (target && !target.folder) {
    if (target.area === "chat") buttons.push(small("대화 열기", () => app.openChat(item.target)));
    if (target.area === "wiki") buttons.push(small("노트 열기", () => open(target.path)),
      small("이력 보기", async () => (await import("./wiki.js")).openHistoryOf(target.path)));
    if (target.area === "dash") buttons.push(small("대시보드 열기", () => app.go("dash", app.state.id, { id: item.target })));
  }
  if (item.k.startsWith("sync.") || item.k === "use.src") buttons.push(small("자료 열기", go("sources")));
  if (item.k.startsWith("sched.")) buttons.push(small("예약 작업 열기", () => jobs(target?.job)));
  if (item.k.startsWith("job.") && !buttons.length) buttons.push(small("위키 열기", go("wiki")));
  const missing = item.deleted ? "삭제됨" : item.k.startsWith("wiki.") ? "지워졌거나 이름이 바뀐 노트" :
    item.k.startsWith("chat.") || item.k === "ask.done" ? "지워진 대화 또는 폴더" : "";
  return h("div", { class: "st-event" }, h("time", { datetime: item.at }, item.at.slice(11, 16)), h("span", { class: "st-actor" }, actors[item.a]),
    h("div", { class: "st-main" }, h("b", null, label), " ", target?.label || missing,
      help([results[item.r], item.d && duration(item.d), item.bf && "이전 기록"].filter(Boolean).join(" · "))),
    buttons.length > 0 && row(buttons));
}
function grouped(items, targets) {
  const groups = [];
  for (const item of items) {
    const previous = groups.at(-1)?.at(-1);
    const key = (it) => targets[it.target]?.folderId || it.target;
    if (previous && item.target && key(item) === key(previous) && item.a === previous.a && item.k === previous.k
        && Date.parse(previous.at) - Date.parse(item.at) <= 1800000) groups.at(-1).push(item);
    else groups.push([item]);
  }
  return groups.map((group) => {
    const first = group[0], lines = group.map((item) => activityLine(item, targets[item.target]));
    const target = targets[first.target];
    return group.length === 1 ? lines : h("details", null, h("summary", null,
      `${first.at.slice(11, 16)} · ${actors[first.a]} · ${targets[target.folderId]?.label || target.label} · ${kinds[first.k]} ${group.length}건`), lines);
  });
}
function timeline({ targets, total, offset, days, items, folders, owners, today }) {
  const areas = { "": "전체", chat: "대화", wiki: "위키", source: "자료", dash: "대시보드", sched: "예약 작업" };
  const choose = (args) => { filters = { ...filters, offset: 0, ...args }; load(); };
  const scopes = Object.entries(targets).filter(([, target]) => !filters.area || target.area === filters.area)
    .sort(([, a], [, b]) => Number(b.folder) - Number(a.folder) || a.label.localeCompare(b.label, "ko"))
    .map(([id, target]) => [id, `${areas[target.area]}${target.folder ? " 폴더" : ""} · ${target.path || target.label}`]);
  const byDay = new Map();
  for (const entry of items) {
    const date = entry.at.slice(0, 10);
    if (!byDay.has(date)) byDay.set(date, []);
    byDay.get(date).push(entry);
  }
  const max = Math.max(1, ...Object.values(days));
  return [card(`활동 ${num(total)}건`, row(
    select("범위", "st-area", filters.area, Object.entries(areas), (area) => choose({ area, scope: "" })),
    select("대상", "st-scope", filters.scope, [["", "전체"], ...scopes], (scope) => choose({ scope })),
    targets[filters.scope]?.folder && h("label", null, h("input", { type: "checkbox", checked: filters.nested === "1",
      "data-key": "st-nested", onchange: (e) => choose({ nested: e.target.checked ? "1" : "0" }) }), " 하위 폴더 포함"),
    select("종류", "st-kind", filters.kind, [["", "모두"], ...Object.entries(kinds), ["draft", "AI 초안"], ["review", "확정"]], (kind) => choose({ kind })),
    select("누가", "st-actor", filters.actor, [["", "모두"], ...Object.entries(actors)], (actor) => choose({ actor })),
    small("필터 초기화", () => choose(all()))),
  help("현재 폴더에 있는 항목을 기준으로 표시합니다. 원문은 기록하지 않습니다. ‘이력 보기’에서 노트의 변경 내용을 비교할 수 있습니다.")),
  !total && help("조건에 맞는 활동이 없습니다. 기간을 늘리거나 필터를 바꿔 보세요."),
  [...byDay].map(([date, entries]) => card(row(date === today ? "오늘" : date, bar(days[date], max, date), `${num(days[date])}건`),
    grouped(entries, targets))),
  total > 100 && row(small("이전 100건", () => choose({ offset: Math.max(0, offset - 100) }), { disabled: !offset }),
    `${num(offset + 1)}–${num(offset + items.length)} / ${num(total)}`,
    small("다음 100건", () => choose({ offset: offset + 100 }), { disabled: offset + items.length >= total })),
  folders.length > 0 && card("폴더별 활동", table("폴더별 활동", ["폴더", "건수"], folders)),
  owners.length > 0 && card("담당자별 활동", help("현재 노트의 담당자를 번호로 구분합니다."),
    table("담당자별 활동", ["담당자", "건수"], owners.map((n, i) => [`담당자 ${i + 1}`, num(n)])))];
}
