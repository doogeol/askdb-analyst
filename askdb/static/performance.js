// Opt-in, in-memory diagnostics. The exported data has no URLs, paths, user text, ids or wall-clock times.
import { h, fill, btn } from "./ui.js";

const LIMIT = 100, DURATION = 120000;
const VIEWS = new Set(["ask", "dash", "wiki", "sources", "files", "diff", "agent", "hub", "settings", "review", "evals", "sql"]);
export function performanceCard(card) {
  let active = false, rows = [], observers = [], timer, current;
  const status = h("p", { class: "help", role: "status" });
  const actions = h("div", { class: "row" });
  function begin(view) {
    if (!active || !VIEWS.has(view)) return;
    if (rows.length >= LIMIT) { stop(); return; }
    const row = { view, paintMs: null, requests: 0, bytes: 0, requestMs: 0, serverMs: null,
      longestTaskMs: null, elements: null, heapMB: null };
    current = { row, start: performance.now() };
    rows.push(row);
    status.textContent = "기록 중 · 화면 " + rows.length + "개 · 2분이 지나면 자동으로 멈춥니다.";
    return current;
  }
  function measure(entry) {
    if (!current || entry.startTime < current.start) return;
    const { row } = current;
    if (entry.entryType === "longtask") {
      row.longestTaskMs = Math.max(row.longestTaskMs || 0, Math.round(entry.duration));
      return;
    }
    row.requests++;
    row.bytes += entry.encodedBodySize || 0;
    row.requestMs += Math.round(entry.duration);
    const timing = entry.serverTiming?.find((part) => part.name === "app");
    if (timing) row.serverMs = (row.serverMs || 0) + Math.round(timing.duration);
  }
  function clicked(event) {
    const link = event.target.closest?.("#tabs a[data-view]");
    if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) begin(link.dataset.view);
  }
  function painted() {
    const view = document.documentElement.dataset.view;
    const sample = current?.row.view === view && current.row.paintMs === null ? current : begin(view);
    if (!sample) return;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (current !== sample || !active) return;
      sample.row.paintMs = Math.round(performance.now() - sample.start);
      sample.row.elements = document.getElementsByTagName("*").length;
      if (performance.memory) sample.row.heapMB = Math.round(performance.memory.usedJSHeapSize / 1048576);
    }));
  }
  function start() {
    rows = [];
    active = true;
    for (const type of ["resource", "longtask"]) {
      if (!window.PerformanceObserver?.supportedEntryTypes?.includes(type)) continue;
      const observer = new PerformanceObserver((list) => list.getEntries().forEach(measure));
      observer.observe({ type });
      observers.push(observer);
    }
    document.addEventListener("click", clicked, true);
    window.addEventListener("askdb-view", painted);
    timer = setTimeout(stop, DURATION);
    begin("settings");
    draw();
  }
  function stop() {
    clearTimeout(timer);
    document.removeEventListener("click", clicked, true);
    window.removeEventListener("askdb-view", painted);
    for (const observer of observers) {
      observer.takeRecords().forEach(measure);
      observer.disconnect();
    }
    observers = [];
    active = false;
    current = null;
    draw();
  }
  function save() {
    const file = new Blob([JSON.stringify({ format: 1, screens: rows }, null, 2)], { type: "application/json" });
    const href = URL.createObjectURL(file);
    const link = h("a", { href, download: "askdb-performance.json", hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(href), 30000);
  }
  function draw() {
    if (!active) status.textContent = rows.length ? "기록 완료 · 화면 " + rows.length + "개" : "기록을 시작한 뒤 느린 메뉴를 열고 여기로 돌아오세요.";
    fill(actions, active ? btn("기록 중지", stop) : btn("기록 시작", start),
      !active && rows.length > 0 && btn("기록 저장", save, { glyph: "down" }),
      !active && rows.length > 0 && btn("기록 지우기", () => { rows = []; draw(); }, { kind: "quiet" }));
  }
  fill(card, status, actions, h("p", { class: "help" }, "화면 종류와 전환 시간, 요청 수와 응답 시간, 전송량, 메모리 등 성능 수치만 이 창에 기록합니다. 주소와 입력 내용은 수집하지 않습니다. 저장하면 JSON 파일로 내려받습니다."));
  draw();
}
