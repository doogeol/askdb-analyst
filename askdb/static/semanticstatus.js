// AI 검색 색인 (의미 검색) outside 설정: one line on the 자료 screen and a small pill in the status bar while an index is
// being made. Both read one status, fetched from `${base}/semantic`: every 5 s while it runs, every 30 s otherwise,
// and not at all while the window is hidden. A failure is told once, as a toast, when the index goes into it.
import { h, icon, btn, toast } from "./ui.js";

const TICK_MS = 5000, IDLE_MS = 30000;
let app = null, last = null, lastFor = null, fetchedAt = 0, timer = null, fetching = null;
const listeners = new Set();
const phases = new Map();  // project id -> the phase seen last, for the toast of a failure

const running = () => last?.phase === "running" || last?.phase === "paused";

function bind(given) {
  if (app) return;
  app = given;
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") refresh(); });
  schedule();
}

function schedule() {
  clearTimeout(timer);
  timer = setTimeout(tick, TICK_MS);
}

function tick() {
  if (document.visibilityState === "visible" && !app.state.ended
      && (running() || app.state.id !== lastFor || Date.now() - fetchedAt >= IDLE_MS)) refresh();
  else schedule();
}

function openSettings() {
  app.closeDrawer?.();
  if (app.openSemanticSettings) app.openSemanticSettings();
  else app.go("settings");
}

function noteFailure(id, status) {
  const before = phases.get(id);
  phases.set(id, status.phase);
  if (before !== undefined && before !== "failed" && status.phase === "failed") {
    toast(`AI 검색 색인을 만들지 못했습니다: ${status.error || status.line}`,
      { ms: 12000, action: { label: "설정 열기", onclick: openSettings } });
  }
}

// Fetches the status now; one request at a time.
export async function refresh() {
  if (!app) return;
  if (fetching) return fetching;
  fetching = (async () => {
    const id = app.state.id;
    if (!id) { last = null; lastFor = null; tell(); return; }
    try {
      const status = await app.api(`${app.base()}/semantic`);
      if (id !== app.state.id) return;  // another project opened meanwhile
      last = status;
      noteFailure(id, status);
    } catch {
      if (id !== lastFor) last = null;  // keep what was known of this project; never what was of another
    }
    lastFor = id;
    fetchedAt = Date.now();
    tell();
  })().finally(() => { fetching = null; schedule(); });
  return fetching;
}

// After a press in 설정 (업데이트, 새로 만들기, ...): the pill and the line follow at once.
export function nudge(given) {
  bind(given);
  refresh();
}

function tell() {
  for (const paint of listeners) paint(last);
}

function listen(paint) {
  listeners.add(paint);
  paint(last);
}

const useWords = (status) => (status.use?.on ? "의미 검색 사용 중"
  : `의미 검색 ${String(status.use?.line || "사용 안 함").replace(/^의미 검색:\s*/, "")}`);

// The line of the 자료 screen: 'AI 검색 색인: 최신 · 의미 검색 사용 중', and 업데이트 when pieces wait.
export function statusLine(given) {
  bind(given);
  const words = h("span", { class: "sem-sl-text" });
  const update = btn("업데이트", async () => {
    try { await app.api(`${app.base()}/semantic/update`, "POST", {}); toast("AI 검색 색인 업데이트를 시작했습니다."); }
    catch (error) { toast(error.message || String(error), { ms: 8000 }); }
    refresh();
  }, { kind: "small", attrs: { "data-key": "src-semantic-update", hidden: true } });
  const more = btn("설정", openSettings, { kind: "quiet small", attrs: { "data-key": "src-semantic-settings",
    "aria-label": "AI 검색 색인 설정 열기" } });
  const line = h("div", { class: "sem-sl", "data-key": "src-semantic", hidden: true },
    icon("spark", "s16"), words, update, more);
  listen((status) => {
    line.hidden = !status;
    if (!status) return;
    line.setAttribute("data-phase", status.phase || "");
    words.textContent = `AI 검색 색인: ${status.line} · ${useWords(status)}`;
    words.title = status.note && status.phase !== "latest" ? status.note : "";
    update.hidden = !(status.enabled && status.model?.present
      && (status.phase === "behind" || status.phase === "failed" || (status.phase === "paused" && status.state === "stopped")));
  });
  // Shown again (the 자료 screen opened): read it afresh.
  if (typeof IntersectionObserver === "function") {
    new IntersectionObserver((seen) => { if (seen.some((e) => e.isIntersecting)) refresh(); }).observe(line);
  }
  return line;
}

// The pill of the status bar: only while the open project's index is being made. Not the sync icon, not its colour.
export function indicator(given) {
  bind(given);
  const words = h("span", { class: "text" });
  const pill = h("button", { type: "button", id: "sb-semantic", class: "sem-pill", "data-key": "sb-semantic", hidden: true,
    onclick: openSettings }, icon("spark", "s16"), words);
  listen((status) => {
    const show = status?.phase === "running";
    pill.hidden = !show;
    if (!show) return;
    words.textContent = `AI 검색 색인 중 ${status.percent || 0}%`;
    pill.title = `${status.line} · 누르면 설정에서 봅니다`;
    pill.setAttribute("aria-label", `AI 검색 색인 중 ${status.percent || 0}%, 설정 열기`);
  });
  return pill;
}
