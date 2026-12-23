// What a wiki note shows of the blocks an answer brought (design: the faithful share): a web app as the app, an
// SVG as its drawing, a ```chart block as the chat's chart and a ```kpi block as the chat's one-number tile. The
// code of each stays behind 코드 보기; it is never the first thing shown.
//
// A web app is a placeholder (its title, 실행, 코드 보기) until 실행 is pressed, and runs only in the chat's frame
// (ask.js runFrame: scripts and forms, opaque origin, no network), from the run route, which serves the block
// of the SAVED note and only the version this PC agreed to (wiki_apps.py). The first run of each version asks
// once. In the editor and in a proposal nothing runs: the placeholder says why.
//
// Exports: hooks(app, {rel, mode}) -> the markdown.js ctx entries (htmlPreview, svgPreview, codeBlock wrapper);
//          exportPdf(app, rel, fallback)  the note as a PDF from the server, or `fallback()` (print) without a browser.
import { h, btn, icon, drawingOverview, fill, openDialog, codeBlock, toast, busy, num } from "./ui.js";
import { runFrame } from "./ask.js";
import { fitFrame, fitId, routeMessage } from "./appfit.js";

const MAX = 512 * 1024;  // htmlapp.MAX_APP
const AGREE = "이 앱은 AI가 만든 코드입니다. 이 PC에서 격리된 상태로 실행합니다.";
const WALLS = "네트워크·저장소·새 창·페이지 이동은 막혀 있습니다. 앱이 바뀌면 다시 묻습니다.";
const IDLE = "AI가 만든 앱입니다. 실행을 누르면 격리된 칸에서 켜집니다.";
const WHY = {
  edit: "편집 중에는 앱을 실행하지 않습니다. 읽기에서 실행하세요.",
  proposal: "위키 문서로 만든 뒤 위키에서 실행할 수 있습니다.",
};
const KINDS = ["bar", "line", "area", "stacked", "scatter", "donut"];

const frames = new Map();  // running frame -> its size handler (appfit.fitFrame().heard)
addEventListener("message", (e) => routeMessage(e, frames));
const started = new Set();  // "rel|version" the person ran: a redraw of the page starts it again

const titleOf = (code) => (/<title[^>]*>([^<]{1,200})<\/title/i.exec(code)?.[1] || "").replace(/\s+/g, " ").trim() || "웹 앱";
const bytesOf = (text) => new TextEncoder().encode(text).length;

// The version an agreement names: the first 20 hex digits of the SHA-256 of the block's text (wiki_apps.version_of).
async function versionOf(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("").slice(0, 20);
}

function codeToggle(code, lang, key) {
  const source = h("div", { class: "preview-code", hidden: true });
  const toggle = btn("코드 보기", () => {
    if (!source.childElementCount) fill(source, codeBlock(code, { lang, key: `${key}-code` }));
    source.hidden = !source.hidden;
    toggle.setAttribute("aria-expanded", String(!source.hidden));
    toggle.lastChild.textContent = source.hidden ? "코드 보기" : "코드 닫기";
  }, { kind: "quiet small", glyph: "code", attrs: { "aria-expanded": "false", "data-key": `${key}-code-btn` } });
  return { toggle, source };
}

// --- a web app ---------------------------------------------------------------------------------------------------

function appBlock(app, code, { rel, mode, key }) {
  const title = titleOf(code);
  const tooBig = bytesOf(code) > MAX;
  const { toggle, source } = codeToggle(code, "html", key);
  const note = h("p", { class: "preview-note" });
  const stage = h("div", { class: "wk-app-stage" });
  const idle = h("p", { class: "wk-app-idle" }, icon("info", "s14"),
    tooBig ? "앱이 너무 커서(512KB 초과) 실행하지 않습니다. 코드 보기로 볼 수 있습니다." : WHY[mode] || IDLE);
  let frame = null, fitter = null, loads = 0, version = null;
  const runnable = mode === "read" && !tooBig && !!rel;
  const runBtn = runnable && btn("실행", (e) => busy(e.currentTarget, () => (frame ? stop() : start(true))),
    { kind: "small primary", attrs: { "data-key": `${key}-run` } });
  const card = h("div", { class: "card preview app-card wk-app", "data-key": key },
    h("div", { class: "preview-bar" }, h("strong", { class: "wk-app-name" }, icon("spark", "s14"), title), runBtn, toggle, note),
    stage, source);
  fill(stage, idle);

  const draw = () => {
    if (runBtn) runBtn.lastChild.textContent = frame ? "중지" : "실행";
    note.textContent = frame ? "격리된 칸에서 실행 중 · 네트워크·저장소 없음" : "";
  };
  function stop(why) {
    if (frame) frames.delete(frame);
    fitter?.stop();
    frame = fitter = null;
    stage.classList.remove("preview-frame");
    if (version) started.delete(`${rel}|${version}`);
    fill(stage, idle);
    if (why) toast(why);
    draw();
  }
  async function start(asked) {
    try {
      version = version || await versionOf(code);
      let state = await app.api(`${app.base()}/wiki/apps/state?${new URLSearchParams({ page: rel, v: version })}`);
      if (state.too_big) { toast("앱이 너무 커서(512KB 초과) 실행하지 않습니다."); return; }
      if (!state.agreed) {
        if (!asked || !(await agree(code, title, key))) return;
        state = await app.api(`${app.base()}/wiki/apps/consent`, "POST", { page: rel, v: version, n: state.n });
      }
      if (!card.isConnected) return;
      run(state.n);
    } catch (failure) {
      if (asked) toast(failure.message || "앱을 실행하지 못했습니다");
    }
  }
  function run(n) {
    for (const old of frames.keys()) if (!old.isConnected) frames.delete(old);
    const id = fitId();
    loads = 0;
    const query = `?${new URLSearchParams({ page: rel, n: String(n), v: version, fit: id })}`;
    frame = runFrame(`${app.base()}/wiki/apps`, query, { title: `웹 앱: ${title}`,
      // A second load is the page navigating (refused by askdb's frame-src): the frame goes.
      onload: () => { if (++loads > 1) stop("앱이 다른 페이지로 이동하려 해서 멈췄습니다."); } });
    stage.classList.add("preview-frame");
    fitter = fitFrame(stage, frame, { id });
    frames.set(frame, (data) => fitter?.heard(data));
    fill(stage, frame);
    started.add(`${rel}|${version}`);
    draw();
  }
  // Drawn again (a save, another view): an app the person ran runs again, without asking (it was agreed to).
  if (runnable) versionOf(code).then((v) => { version = v; if (started.has(`${rel}|${v}`)) start(false); }).catch(() => {});
  return card;
}

// The one-time agreement of a version: what runs and how it is walled in, with its code a press away.
function agree(code, title, key) {
  return new Promise((resolve) => {
    let yes = false;
    const { toggle, source } = codeToggle(code, "html", `${key}-agree`);
    const ok = h("button", { type: "submit", class: "btn primary", "data-key": `${key}-agree-ok` }, "실행");
    const dialog = openDialog({
      title: `앱 실행: ${title}`,
      body: [h("p", null, AGREE), h("p", { class: "help" }, WALLS), h("div", { class: "row" }, toggle), source],
      footer: [btn("취소", () => dialog.close()), ok],
      onSubmit: () => { yes = true; dialog.close(); },
      onClose: () => resolve(yes),
    });
    ok.focus();
  });
}

// --- an SVG, a chart, a KPI ----------------------------------------------------------------------------------------

const cleaned = new Map();  // svg text -> promise of the server's drawing (wiki_apps.clean_svg) or null
const CLEANED_MAX = 60;

function cleanSvg(app, code) {
  if (!cleaned.has(code)) {
    if (cleaned.size >= CLEANED_MAX) cleaned.delete(cleaned.keys().next().value);
    cleaned.set(code, app.api(`${app.base()}/wiki/svg`, "POST", { text: code }).then((got) => got.svg || null, () => null));
  }
  return cleaned.get(code);
}

function svgBlock(app, code, key) {
  const { toggle, source } = codeToggle(code, "svg", key);
  const box = h("div", { class: "wk-svg-box" }, h("p", { class: "wk-app-idle" }, "그림을 그리는 중…"));
  cleanSvg(app, code).then((drawn) => {
    if (!drawn) {
      fill(box, codeBlock(code, { lang: "svg", key: `${key}-plain` }));
      return;
    }
    const picture = h("img", { class: "wk-svg-img", alt: "SVG 그림", src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(drawn)}` });
    fill(box, picture);
    drawingOverview(box, picture);
  });
  return h("figure", { class: "wk-svg" }, box, h("div", { class: "wk-fig-bar" }, toggle), source);
}

const jsonOf = (text) => { try { return JSON.parse(text); } catch { return null; } };

// Drawn at its width by the chat's chart.js (window.drawChart), and again when that changes.
// Drawing also changes the observed height. Commit once in the next frame, after layout delivery.
const pendingCharts = new Set();
const charts = new ResizeObserver((entries) => {
  if (!pendingCharts.size) requestAnimationFrame(() => {
    for (const box of pendingCharts) if (box.isConnected) drawAt(box);
    pendingCharts.clear();
  });
  for (const { target } of entries) pendingCharts.add(target);
});
function drawAt(box) {
  const width = Math.round(box.clientWidth);
  if (!width || box.drawnAt === width) return;
  box.drawnAt = width;
  box.replaceChildren();
  try {
    window.drawChart(box, document.getElementById("tip"), box.spec, { table: true, documentFlow: true });
  } catch {
    box.textContent = "차트를 그릴 수 없습니다.";
  }
}

function chartBlock(code, key) {
  const spec = jsonOf(code);
  if (!spec || typeof spec !== "object" || !Array.isArray(spec.x) || !Array.isArray(spec.series) || !spec.series.length) return null;
  if (spec.type && !KINDS.includes(spec.type) && !KINDS.includes(spec.kind)) return null;
  const box = h("figure", { class: "chart" });
  box.spec = spec;
  charts.observe(box);
  const { toggle, source } = codeToggle(code, "json", key);
  return h("div", { class: "wk-chart" }, h("div", { class: "figure" }, box), h("div", { class: "wk-fig-bar" }, toggle), source);
}

const valueText = (v) => (v === null || v === undefined ? "–" : typeof v === "number" ? num(v) : String(v));

function kpiBlock(code) {
  const spec = jsonOf(code);
  if (!spec || typeof spec !== "object" || Array.isArray(spec) || !("label" in spec)) return null;
  return h("div", { class: "stat wk-kpi" }, h("span", { class: "label" }, String(spec.label ?? "")),
    h("span", { class: "value" }, valueText(spec.value)));
}

// --- the hooks of markdown.js ----------------------------------------------------------------------------------------

// `mode`: "read" (apps run on a press), "edit" (the editor's drawing: nothing runs) or "proposal" (text not in the wiki
// yet). `plain(code, {lang})`: the caller's code block, for every other fence.
export function hooks(app, { rel = "", mode = "read", plain = (code, { lang }) => codeBlock(code, { lang }) } = {}) {
  let n = 0;
  const key = () => `wk-fx-${n++}`;
  return {
    htmlPreview: (code) => appBlock(app, code, { rel, mode, key: key() }),
    svgPreview: (code) => svgBlock(app, code, key()),
    codeBlock: (code, options = {}) => (options.lang === "chart" && chartBlock(code, key()))
      || (options.lang === "kpi" && kpiBlock(code)) || plain(code, options),
  };
}

// --- the note as a PDF ------------------------------------------------------------------------------------------------

// The server draws it (apps as pictures of their first screen). Without Edge or Chrome on this PC: the print window.
export async function exportPdf(app, rel, fallback) {
  let response;
  try {
    response = await fetch(`${app.base()}/wiki/export.pdf?${new URLSearchParams({ path: rel })}`);
  } catch {
    toast("서버에 연결하지 못했습니다");
    return;
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    if (data.code === "no_browser") {
      toast(data.error || "인쇄 창에서 'PDF로 저장'을 고르세요", { ms: 8000 });
      fallback();
    } else toast(data.error || `PDF를 만들지 못했습니다 (HTTP ${response.status})`);
    return;
  }
  const named = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") || "");
  let file = "askdb.pdf";
  try { file = named ? decodeURIComponent(named[1]) : file; } catch { /* keep it */ }
  const address = URL.createObjectURL(await response.blob());
  const link = h("a", { href: address, download: file, hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(address), 1000);
}
