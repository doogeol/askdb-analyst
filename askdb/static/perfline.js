// 성능 한 줄과 자세히 보기: where the time of an answer or an investigation went (a perf summary from the server:
// view.perf of a deep research, entry.timing.perf of a chat answer).
//
// API (ES module):
//   mount(el, source, options?)  -> {update(summary), destroy()}
//     Puts a one-line toggle inside `el` (class pf-line); a click, Enter or Space opens the full panel under it
//     (aria-expanded, label "성능 자세히"). `source` is either
//       - a function returning the newest summary (or a promise of it; null/undefined = nothing yet), polled once a
//         second, or
//       - an object with subscribe(cb) (cb(summary) on every change; it may return an unsubscribe function).
//     The line is summary.now.line while running, else summary.line. It is drawn at most once a second and only when
//     its text changed. The mount ends by itself when `el` leaves the document. A phase that lasts over 30 s is
//     announced once, politely (role=status), never every second.
//     options: {label: "시간 내역" (a word before the line, for a finished work), open: false,
//               key: "" (a name: a panel opened under it stays open when the same key is mounted again)}
//     Chat's live status bar: perfline.mount(statusEl, () => latestPerfSummary).
//   panel(summary)               -> the full view (stacked bar, table, gauges, sub-questions, slowest, diagnosis)
//   lineOf(summary)              -> the text of the line
//   block(summary, options?)     -> a ready element: mount() over a fixed summary (a finished answer)
//   fmtMs(ms), reportOf(summary) -> helpers (tests)
// A diagnosis line with a setting has a button that fires the CustomEvent "askdb:open-setting" on document with
// detail {which: "research"|"chat"|"connection"}; research.js answers it.
// Everything from the server is drawn as text. No inline style attribute; bar widths are the CSS custom property --w.
import { h, fill, btn, num, copyOrShow } from "./ui.js";

const TICK = 1000;
const LONG = 30;  // seconds of one phase before it is announced
const CAT_WORDS = { model: "모델(LLM)", db: "DB 조회(SQL)", rag: "위키/의미 검색", web_search: "웹 검색", web_read: "웹 읽기",
  render: "브라우저 그리기", queue: "대기열/한도 대기", app: "앱 내부 처리", idle: "사이 공백" };
const SETTING_WORDS = { research: "딥리서치 설정 열기", chat: "설정 열기", connection: "연결 설정 열기" };

// 0.4초, 18초, 3분 12초
export function fmtMs(ms) {
  const v = Number(ms);
  if (!Number.isFinite(v) || v <= 0) return "0초";
  if (v < 10000) return `${(Math.max(v, 100) / 1000).toFixed(1)}초`;
  const s = Math.round(v / 1000);
  if (s < 60) return `${s}초`;
  const m = Math.floor(s / 60), rest = s % 60;
  return rest ? `${num(m)}분 ${rest}초` : `${num(m)}분`;
}

const count = (n) => num(Number(n) || 0);
const running = (s) => !!s?.now?.line;
export const lineOf = (s) => (s ? (s.now?.line || s.line || "") : "");

// What the person may paste into a report: a small JSON and a CSV of the table.
export function reportOf(s) {
  const cats = Array.isArray(s?.cats) ? s.cats : [];
  const json = { line: s?.line || "", wall_ms: s?.wall_ms ?? null, busy_ms: s?.busy_ms ?? null, tokens: s?.tokens || null,
    util: s?.util || null, compare: s?.compare || null,
    cats: cats.map((c) => ({ key: c.key, count: c.count, total_ms: c.total_ms, avg_ms: c.avg_ms, p95_ms: c.p95_ms,
      max_ms: c.max_ms, share: c.share })) };
  const head = "key,label,count,total_ms,avg_ms,p95_ms,max_ms,share";
  const quote = (t) => `"${String(t ?? "").replace(/"/g, '""')}"`;
  const rows = cats.map((c) => [c.key, quote(c.label || CAT_WORDS[c.key] || c.key), c.count, c.total_ms, c.avg_ms, c.p95_ms,
    c.max_ms, c.share].map((v) => v ?? "").join(","));
  return `${JSON.stringify(json, null, 2)}\n\n${[head, ...rows].join("\n")}\n`;
}

// --- the full view ------------------------------------------------------------------------------

const narrow = () => typeof matchMedia === "function" && matchMedia("(max-width: 699px)").matches;

function fold(title, ...content) {
  const kids = content.flat().filter(Boolean);
  if (!kids.length) return null;
  return h("details", { class: "pf-fold", open: !narrow() }, h("summary", null, title), kids);
}

function barOf(cats) {
  const shown = cats.filter((c) => Number(c.share) > 0);
  if (!shown.length) return null;
  const bar = h("div", { class: "pf-bar", role: "img",
    "aria-label": `시간 비율: ${shown.map((c) => `${c.label || CAT_WORDS[c.key] || c.key} ${count(Math.round(c.share))}%`).join(", ")}` },
  shown.map((c) => {
    const seg = h("span", { class: `pf-seg pf-c-${c.key}`, title: `${c.label || c.key} ${count(Math.round(c.share))}%` });
    seg.style.setProperty("--w", `${Math.max(0, Math.min(100, Number(c.share)))}%`);
    return seg;
  }));
  const legend = h("ul", { class: "pf-legend" }, shown.map((c) => h("li", null,
    h("span", { class: `pf-dot pf-c-${c.key}`, "aria-hidden": "true" }),
    h("span", { class: "pf-lg-name" }, c.label || CAT_WORDS[c.key] || c.key),
    h("span", { class: "pf-lg-val" }, `${count(Math.round(c.share))}%`))));
  return [bar, legend];
}

function tableOf(cats) {
  const rows = cats.filter((c) => (c.count || 0) > 0 || (c.total_ms || 0) > 0);
  if (!rows.length) return null;
  const heads = ["항목", "횟수", "합계", "평균", "가장 느림(p95/최대)", "가장 느린 것"];
  return h("div", { class: "tablewrap pf-table", tabindex: "0", role: "region", "aria-label": "시간 내역 표" },
    h("table", null,
      h("thead", null, h("tr", null, heads.map((t, i) => h("th", { scope: "col", class: i > 0 && i < 5 ? "num" : null }, t)))),
      h("tbody", null, rows.map((c) => h("tr", null,
        h("th", { scope: "row", class: "pf-name" }, h("span", { class: `pf-dot pf-c-${c.key}`, "aria-hidden": "true" }),
          c.label || CAT_WORDS[c.key] || c.key),
        h("td", { class: "num" }, count(c.count)),
        h("td", { class: "num" }, fmtMs(c.total_ms)),
        h("td", { class: "num" }, fmtMs(c.avg_ms)),
        h("td", { class: "num" }, `${fmtMs(c.p95_ms)} / ${fmtMs(c.max_ms)}`),
        h("td", { class: "pf-slow", title: c.slowest || null }, c.slowest || "–"))))));
}

const INFLIGHT = { model: "모델 호출", web: "웹", web_read: "웹 읽기", web_search: "웹 검색", db: "DB", rag: "검색" };

function gauges(s) {
  const lines = [];
  const now = s.now;
  if (now?.inflight && Object.keys(now.inflight).length) {
    const slots = Number(now.slots) || 0;
    lines.push(Object.entries(now.inflight).filter(([, n]) => Number(n) > 0).map(([k, n]) => {
      const word = INFLIGHT[k] || k;
      return k === "model" && slots ? `${word} ${count(n)}/${count(slots)} 진행` : `${word} ${count(n)}`;
    }).join(" · ") || "");
  }
  if (s.util && Number.isFinite(Number(s.util.busy_pct))) lines.push(`병렬 칸 ${count(Math.round(s.util.busy_pct))}% 사용`);
  const t = s.tokens;
  if (t) {
    lines.push(`토큰 입력 ${count(t.in)} · 출력 ${count(t.out)}`);
    if (t.per_s != null) lines.push(`초당 ${num(Math.round(t.per_s * 10) / 10)} 토큰`);
    if (t.ttft_ms != null) lines.push(`첫 토큰까지 ${fmtMs(t.ttft_ms)}`);
  }
  const kept = lines.filter(Boolean);
  if (!kept.length) return null;
  return h("ul", { class: "pf-gauges" }, kept.map((t) => h("li", null, t)));
}

function subsOf(s) {
  const subs = Array.isArray(s.subs) ? s.subs : [];
  if (!subs.length) return null;
  return h("ol", { class: "pf-subs" }, subs.map((q) => h("li", null,
    h("span", { class: "pf-sub-name", title: q.label || q.qid }, q.label || q.qid),
    h("span", { class: "pf-sub-ms" }, fmtMs(q.total_ms)),
    q.slowest && h("span", { class: "chip pf-badge", title: "가장 느린 단계" }, `가장 느린 단계: ${q.slowest}`))));
}

function topOf(s) {
  const top = Array.isArray(s.top) ? s.top.slice(0, 5) : [];
  if (!top.length) return null;
  return h("ol", { class: "pf-top" }, top.map((t) => h("li", null,
    h("span", { class: "pf-top-ms" }, fmtMs(t.ms)),
    h("span", { class: "pf-top-why", title: t.why || null }, t.why || CAT_WORDS[t.cat] || t.cat || ""))));
}

function diagnosisOf(s) {
  const list = Array.isArray(s.diagnosis) ? s.diagnosis : [];
  if (!list.length) return null;
  return h("ul", { class: "pf-diag" }, list.map((d) => h("li", null,
    h("span", { class: "pf-diag-text" }, d.text),
    d.setting && btn(SETTING_WORDS[d.setting] || "설정 열기", () => {
      document.dispatchEvent(new CustomEvent("askdb:open-setting", { detail: { which: d.setting } }));
    }, { kind: "quiet small" }))));
}

// Never fall back to a supplied label or tool name, even when opening a saved answer.
const APP_STEPS = { mcp_ready: "조회 도구 서버 준비", cli_start: "AI 프로그램 시작", report_check: "결과 검토·정리",
  report: "결과 전달·정리", hooks: "답변 후처리", persist: "저장", external: "외부 도구 실행", other: "기타 처리" };

function appSteps(s) {
  if (!Array.isArray(s?.app_steps) || !s.app_steps.length) return null;
  const rows = s.app_steps.map((step) => h("li", null,
    h("span", { class: "pf-sub-name" }, Object.hasOwn(APP_STEPS, step.key) ? APP_STEPS[step.key] : APP_STEPS.other),
    h("span", null, `${count(step.count)}회`), h("span", { class: "pf-sub-ms" }, fmtMs(step.total_ms))));
  return fold("앱 내부 처리 세부 내역", h("ul", { class: "pf-subs" }, rows),
    s.app_steps.some((step) => step.key === "report" || step.key === "report_check")
      && h("p", { class: "help" }, "결과 정리에는 필요에 따라 SQL 재실행과 차트 확인 시간이 포함됩니다."));
}

export function panel(s) {
  const cats = Array.isArray(s?.cats) ? s.cats : [];
  const copy = btn("성능 보고서 복사", () => copyOrShow(reportOf(s), "성능 보고서를 복사했습니다", "성능 보고서"),
    { kind: "small", attrs: { "data-key": "pf-copy" } });
  return h("div", { class: "pf-panel" },
    s?.wall_ms != null && h("p", { class: "pf-wall" }, `실제 경과 시간 ${fmtMs(s.wall_ms)}`,
      s.busy_ms != null && ` · 작업 시간 합계 ${fmtMs(s.busy_ms)}`),
    cats.length > 0 && h("p", { class: "help" }, "동시에 진행한 작업은 각각 더합니다. 비율은 작업 시간과 사이 공백의 합",
      s.summed_ms != null && `(${fmtMs(s.summed_ms)})`, "을 기준으로 하므로 실제 경과 시간과 다를 수 있습니다."),
    barOf(cats),
    appSteps(s),
    s?.compare?.text && h("p", { class: "pf-compare" }, s.compare.text),
    diagnosisOf(s || {}),
    fold("항목별 시간", tableOf(cats)),
    fold("지금 상태", gauges(s || {})),
    fold("하위 질문별", subsOf(s || {})),
    fold("가장 느린 5가지", topOf(s || {})),
    h("div", { class: "row pf-acts" }, copy));
}

// --- the one line -------------------------------------------------------------------------------

let seq = 0;

// Opened panels by `options.key`: a card drawn again (a new sub-question status) keeps its panel open.
const OPENED = new Set();

export function mount(el, source, options = {}) {
  const id = `pf${++seq}`;
  const { label = "", key = "" } = options;
  const open = options.open || (key !== "" && OPENED.has(key));
  let latest = null, drawnLine = null, drawnKey = null, expanded = open, timer = null, off = null, dead = false;
  let phase = "", phaseSince = 0, announced = "";
  const words = h("span", { class: "pf-words" });
  const toggle = h("button", { type: "button", class: "pf-toggle", "aria-expanded": String(open), "aria-controls": `${id}-p`,
    "aria-label": "성능 자세히" }, h("span", { class: "pf-caret", "aria-hidden": "true" }), label && h("span", { class: "pf-label" }, label), words);
  const body = h("div", { class: "pf-body", id: `${id}-p`, hidden: !open });
  const live = h("span", { class: "sr", role: "status" });
  const root = h("div", { class: "pf-root" }, toggle, live, body);
  el.append(root);

  const draw = () => {
    const text = lineOf(latest);
    root.hidden = !latest || !text;
    if (text !== drawnLine) {
      drawnLine = text;
      words.textContent = text;
      words.setAttribute("title", text);
      toggle.setAttribute("title", text);
    }
    if (expanded) {
      const key = JSON.stringify(latest);
      if (key !== drawnKey && !body.contains(document.activeElement)) {
        drawnKey = key;
        fill(body, panel(latest || {}));
      }
    }
    watchPhase();
  };

  // A phase of one kind that lasts long is said once; the seconds are not part of its name.
  const watchPhase = () => {
    const name = running(latest) ? lineOf(latest).split("·")[0].replace(/^지금:\s*/, "").trim() : "";
    if (name !== phase) { phase = name; phaseSince = Date.now(); return; }
    const secs = Math.floor((Date.now() - phaseSince) / 1000);
    if (name && secs >= LONG && announced !== name) {
      announced = name;
      live.textContent = `${name} ${count(LONG)}초째`;
    }
  };

  const take = (value) => { latest = value || null; };
  const poll = async (first = false) => {
    if (dead) return;
    if (!first && !el.isConnected) { destroy(); return; }
    if (typeof source === "function") {
      try { take(await source()); } catch { /* the next beat asks again */ }
    }
    if (!dead) draw();
  };

  const destroy = () => {
    dead = true;
    clearInterval(timer);
    if (typeof off === "function") off();
    root.remove();
  };

  toggle.addEventListener("click", () => {
    expanded = !expanded;
    if (key !== "") { if (expanded) OPENED.add(key); else OPENED.delete(key); }
    toggle.setAttribute("aria-expanded", String(expanded));
    body.hidden = !expanded;
    root.classList.toggle("open", expanded);
    drawnKey = null;
    draw();
  });
  if (open) root.classList.add("open");

  if (source && typeof source.subscribe === "function") {
    off = source.subscribe((value) => { take(value); });
    timer = setInterval(() => { if (!el.isConnected) destroy(); else draw(); }, TICK);
  } else {
    timer = setInterval(() => poll(), TICK);
  }
  if (typeof source === "function") poll(true); else draw();
  return { update(value) { take(value); draw(); }, destroy };
}

// A finished work: the line is closed, the panel opens on a press.
export function block(summary, options = {}) {
  const box = h("div", { class: "pf-block" });
  mount(box, () => summary, options);
  return box;
}
