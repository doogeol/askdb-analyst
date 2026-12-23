// 위키 가이드 (docs/design-wiki-guide.md 4, 7.3-7.5): the summary of a guide, the wizard that makes one (목적과 유형 ·
// 자료 · 특징 · 개요 · 시험), the card of a wiki that has pages and no guide, the lines a guided build adds to its result card and the "이 문서는 왜 있나" line of the info
// pane. Everything the server says is shown as text; nothing here decides a limit or a hash. The guide is a draft
// in this module until "다음" (step 3) saves it, the outline until "개요 확정" saves it.
import { guideCheck } from "./wikiguidecheck.js";
import { h, icon, fill, btn, busy, callout, openDialog, openMenu, confirmDialog, summary, toast, num } from "./ui.js";
import { glyph } from "./busy.js";
import { actionRow } from "./fit.js";
import { added, refreshJobs, registerKind } from "./aijobs.js";
import { openLimits, sourceCheck } from "./wikilimits.js";

let app = null;
let hooks = { blocked: () => "", started: () => {}, reload: () => {} };
let uid = 0;

const POLL = 1500;
const STEPS = ["목적과 유형", "자료", "특징", "개요"];
const STEP_TEST = "시험";   // the fifth step, once there is an outline with items
const SAMPLE_ITEMS = 3, SAMPLE_PARTS = 12;   // what a trial build writes and reads at most (wiki_sample.py)
const QUICK = [["shorter", "더 짧게"], ["longer", "더 길게"], ["easier", "더 쉽게"], ["expert", "더 전문적으로"], ["polite", "존댓말"],
  ["plain", "평서형"], ["brief", "개조식"], ["stricter", "근거 더 엄격히"]];
const STATE_WORDS = { done: "끝남", stopped: "멈춤", skipped: "건너뜀" };
const NARROW = "(max-width:719px)";
const NEED_SUBJECT = "무엇에 관한 위키인지 한 문장으로 적어 주세요.";
const NEED_TYPE = "어떤 위키를 만들지 하나 골라 주세요.";
const NEED_ITEMS = "닫힌 개요에는 문서가 하나 이상 있어야 합니다.";
const LEAVE = "가이드를 저장하지 않고 닫을까요?";
const MASK_COPY = "가릴 것은 모델에 주는 지시입니다. 비밀값 패턴은 askdb가 가리지만, 이름처럼 패턴이 없는 것은 빠질 수 있습니다. 확정하기 전에 확인하세요.";
const CONSENT = (connection) => `선택한 자료의 문서 내용(비밀값은 가림)이 ${connection}로 전송됩니다. 원본 파일은 보내지 않습니다.`;
const TIME_LIMITS = [["", "제한 없음"], ["30", "30분"], ["60", "1시간"], ["180", "3시간"]];
const BAD_TITLE = /[/\\:*?"<>|\r\n]+/g;
// What a type's defaults may fill in (and the person's own typing keeps): the guide's own fields, not its text lists.
const DEFAULTED = ["name", "audience", "mask", "character.depth", "character.group_by", "character.length", "character.tone",
  "character.language", "character.evidence", "character.quote_chars", "character.unknown", "character.conflict",
  "character.as_of", "character.links", "character.naming", "character.page_cap", "character.read_scope"];
const ADVANCED = new Set(["name", "audience_note", "mask", "notes", "character.group_by", "character.evidence",
  "character.quote_chars", "character.unknown", "character.conflict", "character.as_of", "character.links",
  "character.naming", "character.read_scope"]);
const REASONS = { lens: "가이드와 관련 없어 읽지 않음", cap: "문서당 한도를 넘어 읽지 않음", failed: "읽지 못함", unread: "아직 읽지 않음",
  pages: "위키 문서 수 한도(2,000개)를 넘어 만들지 않음" };
const NOT_DONE_SHOWN = 100;

// --- small helpers ---------------------------------------------------------------------------------------------------

const api = (tail, method, body) => app.api(`${app.base()}${tail}`, method, body);
const clone = (value) => (value === undefined ? value : JSON.parse(JSON.stringify(value)));
const sig = (value) => JSON.stringify(value);
const get = (object, path) => path.split(".").reduce((at, key) => (at === null || at === undefined ? at : at[key]), object);
function put(object, path, value) {
  const keys = path.split(".");
  const last = keys.pop();
  const target = keys.reduce((at, key) => { if (typeof at[key] !== "object" || at[key] === null) at[key] = {}; return at[key]; }, object);
  target[last] = value;
}
const typeOf = (server, id) => server.types.find((t) => t.id === id) || null;
const enumList = (server, name) => server.enums?.[name] || [];
const wordOf = (server, name, value) => enumList(server, name).find((e) => e.value === value)?.word || String(value ?? "");
const range = (lo, hi) => (lo === hi ? num(lo) : `${num(lo)}~${num(hi)}`);
const keyOf = (text) => String(text || "").normalize("NFC").replace(/\s+/g, " ").trim().toLocaleLowerCase();
const lines = (text) => String(text || "").split("\n").map((l) => l.trim()).filter(Boolean);
const words = (text) => String(text || "").split(/[,，、\n]/).map((w) => w.trim()).filter(Boolean);

export function bytesWords(bytes) {
  const n = Math.max(0, Number(bytes) || 0);
  if (n >= 1048576) return `${num(Math.round(n / 104857.6) / 10)} MB`;
  if (n >= 1024) return `${num(Math.round(n / 102.4) / 10)} KB`;
  return `${num(n)} B`;
}

function hoursWords(minutes) {
  const total = Math.max(1, Math.round(minutes));
  return total < 60 ? `${total}분` : `${Math.floor(total / 60)}시간${total % 60 ? ` ${total % 60}분` : ""}`;
}
export function minutesWords(lo, hi) {
  const a = Math.max(1, Math.round(lo || 0)), b = Math.max(a, Math.round(hi || 0));
  return a === b ? `약 ${hoursWords(a)}` : b < 60 ? `약 ${a}~${b}분` : `약 ${hoursWords(a)}~${hoursWords(b)}`;
}

// The two lines of the summary (4.6) and of step 4: what a build would read and cost. `null` without an estimate.
export function estimateLines(est) {
  if (!est) return [];
  const read = est.parts_selected ?? est.parts_lens ?? est.parts ?? 0;
  return [`읽을 부분 ${num(read)}개 중 새로 읽을 것 ${num(est.parts_uncached ?? 0)}개 · 쓸 문서 ${range(est.pages?.low ?? 0, est.pages?.high ?? 0)}개`,
    `모델 호출 약 ${range(est.calls_low ?? 0, est.calls_high ?? 0)}회 · ${minutesWords(est.minutes_low, est.minutes_high)}${est.workers > 1 ? ` · 최대 ${num(est.workers)}개 동시 작업` : ""}`];
}

function reopenAfter(reopen) {
  const dialog = document.getElementById("dlg");
  const back = () => {
    if (dialog.open) return;   // the event of the dialog this one replaced
    dialog.removeEventListener("close", back);
    reopen();
  };
  dialog.addEventListener("close", back);
}

// --- start ------------------------------------------------------------------------------------------------------------

// hooks: { blocked(): why a model step cannot start now ("" when it can), started(): the build runs, reload(): the wiki
// list is read again }.
export function initGuide(given, given_hooks) {
  app = given;
  hooks = { ...hooks, ...given_hooks };
  registerKind("wiki_guide", {
    name: (job) => job.title || "가이드 작업",
    word: (job) => (job.target === "guide:check" ? "가이드 점검 중" : job.target === "guide:outline" ? "AI 개요 제안 중" : job.target === "guide:sample" ? "시험 빌드 중" : "AI 가이드 초안 만드는 중"),
    open: (job) => { openFromJob(job); },
  });
}

export const readGuide = () => api("/wiki/guide");

// Open a saved guide only. A failed read must not silently switch to a basic build.
export async function enter() {
  const turn = app.state.turn;
  try {
    const server = await readGuide();
    if (turn !== app.state.turn) return;
    if (server.guide) openSummary(server);
    else {
      toast(server.problems?.[0] || "저장된 가이드가 바뀌었습니다. 다시 열어 주세요.");
      hooks.reload();
    }
  } catch (error) {
    if (turn === app.state.turn) toast(error.message);
  }
}

export const makeGuide = (server) => openWizard(server, { fromPages: true });

// --- the card of a wiki with pages and no guide (4.1, 4.7) --------------------------------------------------------------

// The guide as the server has it when its card is to be shown (pages, no guide, not set aside); null otherwise.
export async function retrofitOf() {
  try {
    const server = await readGuide();
    return server.retrofit?.card && !server.guide ? server : null;
  } catch {
    return null;
  }
}

// "가이드 만들기" reads the guide again first: a guide saved meanwhile opens its summary, not a second wizard.
export async function startRetrofit() {
  let server = null;
  try { server = await readGuide(); } catch (error) { toast(error.message); return; }
  if (server.guide) openSummary(server);
  else openWizard(server, { fromPages: true });
}

// `changed()` is called when the card is set aside (the caller draws its list again).
export function retrofitCard(server, changed) {
  const pages = server.retrofit?.pages || 0;
  return h("div", { class: "card wk-card wg-retro", role: "region", "aria-label": "위키 가이드", "data-key": "wk-retro" },
    h("p", { class: "wk-stage" }, "이 위키에는 가이드가 없습니다"),
    h("p", { class: "help" }, `가이드는 어떤 위키를 어떤 기준으로 만들지 정해 두는 것입니다. ${pages ? `지금 있는 문서 ${num(pages)}개로 개요를 채울 수 있습니다. ` : ""}가이드를 저장해도 지금 있는 문서는 바뀌지 않습니다.`),
    h("div", { class: "row" },
      btn("가이드 만들기", (event) => busy(event.currentTarget, startRetrofit), { kind: "small", attrs: { "data-key": "wk-retro-make" } }),
      btn("나중에", (event) => busy(event.currentTarget, async () => {
        try {
          await api("/wiki/guide/card", "POST", { dismiss: true });
          changed();
        } catch (error) {
          toast(error.message);
        }
      }), { kind: "quiet small", attrs: { "data-key": "wk-retro-later" } })));
}

async function openFromJob(job) {
  if (job.target === "guide:check") { guideCheck(app, { changed: hooks.reload }); return; }
  let server = null;
  try { server = await readGuide(); } catch (error) { toast(error.message); return; }
  const kind = job.target === "guide:sample" ? "sample" : job.target === "guide:outline" ? "outline" : "draft";
  if (!server.guide) { toast("저장된 가이드가 없습니다."); return; }
  if (kind === "sample" && !server.outline?.items?.length) { toast("먼저 개요를 확정하세요."); return; }
  openWizard(server, { step: { draft: 0, outline: 3, sample: 4 }[kind], job: { kind, id: job.id } });
}

// --- the summary (4.6) ---------------------------------------------------------------------------------------------

function infoLine(text) { return text ? h("p", { class: "wg-line" }, text) : null; }

export function openSummary(server, { notice } = {}) {
  const guide = server.guide, est = server.estimate, outline = server.outline;
  const type = typeOf(server, guide.type);
  const rows = server.sources.length ? server.sources : Object.keys(guide.sources || {}).map((source) => ({ source, documents: 0, role: guide.sources[source].role }));
  const reading = rows.filter((row) => row.role !== "ignore");
  const items = outline?.items?.length || 0, must = (outline?.items || []).filter((i) => i.must).length;
  const closed = !!type?.closed;
  const connection = app.state.status?.ai?.label || "설정한 AI 연결";
  const minutes = h("select", { id: "wg-minutes", "data-key": "wg-minutes" }, TIME_LIMITS.map(([value, word]) => h("option", { value }, word)));
  const reason = h("p", { class: "error", id: "wg-why", role: "status" });
  const start = h("button", { type: "submit", class: "btn primary", "aria-describedby": "wg-why", "data-key": "wg-start" },
    server.waiting ? "자료 준비 후 시작" : "시작");
  let acknowledged = false;
  const names = reading.map((row) => row.source);
  // A build too big for one run comes with its batches (estimate.batches); all are ticked until the person says otherwise.
  const batches = Array.isArray(est?.batches) ? est.batches : [];
  const ticked = new Set(batches.map((b) => b.id));
  const existing = (server.pages?.total || 0) > 0;
  const reuse = existing ? h("input", { type: "checkbox", id: "wg-reuse", "data-key": "wg-reuse", checked: true }) : null;

  const why = () => hooks.blocked(server.waiting) || (!names.length ? "읽을 자료가 없습니다. 가이드 고치기에서 자료를 고르세요."
    : closed && !items ? "닫힌 개요는 문서를 정한 뒤에 시작할 수 있습니다. 가이드 고치기에서 개요를 확정하세요."
      : batches.length && !ticked.size ? "나눠서 만들 묶음을 하나 이상 고르세요." : "");
  const paintReason = () => {
    const problem = why();
    reason.textContent = problem;
    reason.hidden = !problem;
    start.disabled = !!problem;
  };

  const batchBox = batches.length ? h("fieldset", { class: "wg-batches", "data-key": "wg-batches" }, h("legend", null, "나눠서 만들기"),
    batches.map((b) => h("label", { class: "check wg-batch" },
      h("input", { type: "checkbox", checked: true, "data-key": `wg-batch-${b.id}`,
        onchange: (event) => { if (event.target.checked) ticked.add(b.id); else ticked.delete(b.id); paintReason(); } }),
      h("span", { class: "wg-batch-body" },
        h("span", { class: "wg-batch-label" }, b.label),
        h("span", { class: "help" }, [`문서 ${num(b.documents || 0)}개`, `새로 읽을 부분 ${num(b.parts_uncached || 0)}개`,
          `호출 약 ${range(b.calls_low || 0, b.calls_high || 0)}회 · ${minutesWords(b.minutes_high, b.minutes_high)}`].join(" · ")),
        b.big && h("span", { class: "wg-batch-big" }, "한 문서가 커서 한도를 넘습니다")))),
    h("p", { class: "help" }, "한 묶음이 끝날 때마다 문서를 저장하므로 중간에 멈춰도 만든 문서는 남습니다.")) : null;
  const scaleBox = h("div", { class: "wg-scale" });
  const paintScale = () => {
    const large = est?.large || server.scale?.large || server.scale?.warning;
    if (!large) { fill(scaleBox); return; }
    const calls = est?.calls_high;
    const text = server.scale?.warning || (est ? `자료가 많습니다 · 호출 약 ${range(est.calls_low, est.calls_high)}회 · ${minutesWords(est.minutes_low, est.minutes_high)} · 일부는 얕게 읽습니다` : "자료가 많습니다 · 일부는 얕게 읽습니다");
    if (acknowledged) { fill(scaleBox, callout("info", "자동 깊이로 계속합니다 · 일부는 얕게 읽습니다.")); return; }
    fill(scaleBox, callout("warn", [h("p", null, text), calls ? h("p", { class: "help" }, "아래 세 가지 중 하나를 고를 수 있습니다.") : null,
      h("div", { class: "row wg-scale-row" },
        btn("범위 좁히기", () => openWizard(server, { step: 1 }), { kind: "small", attrs: { "data-key": "wg-narrow" } }),
        btn("나눠서 만들기", () => batchBox?.querySelector("input")?.focus(), { kind: "small", attrs: { "data-key": "wg-split", disabled: !batches.length, "aria-describedby": "wg-split-note" } }),
        !batches.length && h("span", { class: "help", id: "wg-split-note" }, "나눌 수 있는 묶음이 없습니다"),
        btn("자동 깊이로 계속", (event) => busy(event.currentTarget, async () => {
          try {
            if (guide.character.depth !== "auto") {
              const next = clone(guide);
              next.character.depth = "auto";
              await api("/wiki/guide", "PUT", { guide: next, base_version: server.version });
              const fresh = await readGuide();
              dialog.close();
              openSummary(fresh, { notice: "깊이를 자동으로 바꿨습니다." });
              return;
            }
            acknowledged = true;
            paintScale();
          } catch (error) {
            dialog.setError(error);
          }
        }), { kind: "small", attrs: { "data-key": "wg-auto-depth" } }))],
    { head: "많은 자료" }));
  };

  const drift = server.drift?.warn ? callout("warn", h("p", null, server.drift.words || "자료가 많이 바뀌었습니다."),
    { action: btn("개요 다시 제안받기", () => openWizard(server, { step: 3, propose: true }), { kind: "small", attrs: { "data-key": "wg-redo-outline" } }) }) : null;
  const problems = (server.problems || []).length ? callout("warn", h("ul", { class: "wg-problems" }, server.problems.map((p) => h("li", null, p))), { head: "가이드 파일에 문제가 있습니다" }) : null;
  const text = estimateLines(est);

  const dialog = openDialog({
    title: "위키 만들기", cls: "wg-summary",
    body: [
      notice && callout("info", notice),
      problems,
      h("section", { class: "card wg-card", "aria-label": "가이드 요약" },
        h("div", { class: "wg-card-head" },
          h("p", { class: "wg-card-name" }, [guide.name, (type?.name || guide.type) !== guide.name && (type?.name || guide.type), `가이드 ${num(guide.version)}판`].filter(Boolean).join(" · ")),
          btn("가이드 고치기", () => openWizard(server, {}), { kind: "small", attrs: { "data-key": "wg-edit-guide" } })),
        infoLine(`${guide.subject} · 읽는 사람: ${wordOf(server, "audience", guide.audience)}`),
        infoLine(`개요 ${num(items)}개${must ? ` (꼭 필요 ${num(must)})` : ""} · 자료 ${num(reading.length)}개 (기준 ${num(rows.filter((r) => r.role === "authoritative").length)}) · 깊이 ${wordOf(server, "depth", guide.character.depth)}`)),
      h("div", { class: "wg-estimate", "aria-live": "polite" }, text.length ? text.map((line) => h("p", { class: "wg-line" }, line))
        : h("p", { class: "help" }, server.waiting
          ? `첫 동기화 중입니다. 자료가 준비되면 자동으로 위키를 만듭니다. 읽을 자료는 ${names.join(", ")}입니다.`
          : "자료를 동기화하면 읽을 양과 걸리는 시간을 알려 드립니다.")),
      scaleBox, batchBox, drift,
      server.pages?.total > 0 && h("div", { class: "row" }, btn("가이드 준수 점검", () => guideCheck(app, { changed: hooks.reload }),
        { kind: "small", attrs: { "data-key": "wg-check" } })),
      reuse && h("div", { class: "wg-reuse" },
        h("label", { class: "check", for: "wg-reuse" }, reuse, "지금 있는 메모로 다시 쓰기 (다시 읽지 않음)"),
        h("p", { class: "help" }, "예전에 읽은 메모를 그대로 씁니다. 가이드에 맞춰 새로 읽으려면 이 칸을 끄세요.")),
      server.sample && !server.sample.stale && infoLine("시험 빌드에서 쓴 것은 다시 부르지 않습니다."),
      h("div", { class: "field wg-minutes" }, h("label", { for: "wg-minutes" }, "시간 한도"), minutes),
      cachePanel(async (notice) => { openSummary(await readGuide(), { notice }); }),
      h("p", { class: "help" }, CONSENT(connection)),
      h("p", { class: "wg-limits" }, btn("위키 만들기 한계", () => { openLimits(app, { sources: names }); reopenAfter(() => openSummary(server)); },
        { kind: "quiet small", attrs: { "data-key": "wg-limits" } })),
      reason,
    ],
    footer: [btn("취소", () => dialog.close(), { attrs: { "data-key": "wg-cancel" } }), start],
    onSubmit: () => {
      if (start.disabled) return;
      busy(start, async () => {
        await api("/wiki/build", "POST", { sources: names, ...(minutes.value ? { minutes: Number(minutes.value) } : {}),
          guide_version: guide.version, ...(outline ? { outline_version: outline.version } : {}),
          ...(reuse?.checked ? { reuse_notes: true } : {}),
          ...(batches.length ? { batches: batches.filter((b) => ticked.has(b.id)).map((b) => b.id) } : {}) });
        dialog.close();
        hooks.started();
      }).catch(async (error) => {
        if (["guide_changed", "outline_required", "guide_required"].includes(error.code)) {
          try {   // the message first, then the guide as it is now
            const fresh = await readGuide();
            if (fresh.guide) { openSummary(fresh, { notice: error.message }); return; }
            dialog.close();
            toast(error.message);
            hooks.reload();
            return;
          } catch { /* the plain error below */ }
        }
        dialog.setError(error);
        hooks.reload();
      });
    },
  });
  paintScale();
  paintReason();
  return dialog;
}

// "캐시": how big the build's cache is, and a clean-up that shows what would go first. It never touches wiki pages.
function cachePanel(reopen) {
  let loaded = false;
  const line = h("p", { class: "wg-line", "aria-live": "polite" }, "불러오는 중입니다.");
  const box = h("details", { class: "wg-cache", "data-key": "wg-cache", ontoggle: async () => {
    if (!box.open || loaded) return;
    loaded = true;
    try {
      const c = await api("/wiki/cache");
      line.textContent = `캐시 파일 ${num(c.files || 0)}개 · 크기 ${bytesWords(c.bytes)}${c.per_1000_parts_bytes ? ` · 1,000부분마다 약 ${bytesWords(c.per_1000_parts_bytes)}` : ""}`;
    } catch (error) {
      loaded = false;
      line.textContent = error.message;
    }
  } },
  summary("캐시"),
  h("div", { class: "wg-cache-body stack" }, line,
    h("p", { class: "help" }, "읽은 결과를 모아 둔 파일입니다. 정리해도 위키 문서는 지우지 않습니다."),
    h("div", { class: "row" }, btn("캐시 정리", (event) => busy(event.currentTarget, () => cleanCache(reopen)),
      { kind: "small", attrs: { "data-key": "wg-cache-clean" } }))));
  return box;
}

async function cleanCache(reopen) {
  let dry = null;
  try { dry = await api("/wiki/cache/clean", "POST", { dry: true }); } catch (error) { toast(error.message); return; }
  if (!dry.removed) { toast("정리할 캐시가 없습니다."); return; }
  const ok = await confirmDialog({ title: "캐시 정리", ok: "정리",
    text: `지금 만들 때 쓰이지 않는 캐시 파일 ${num(dry.removed)}개(${bytesWords(dry.bytes)})를 지웁니다. 위키 문서는 지우지 않습니다.` });
  let notice = "";
  if (ok) {
    try {
      const done = await api("/wiki/cache/clean", "POST", {});
      notice = `캐시 파일 ${num(done.removed)}개(${bytesWords(done.bytes)})를 정리했습니다.`;
    } catch (error) { notice = error.message; }
  }
  await reopen(notice);
}

// --- the wizard: state -----------------------------------------------------------------------------------------------

function newState(server, opts) {
  const base = typeOf(server, "rules");
  const guide = server.guide ? clone(server.guide) : { ...clone(base.defaults), type: "" };
  const closed = !!typeOf(server, guide.type)?.closed;
  const stored = server.outline;
  const S = { server, guide, version: server.version || 0, fresh: !server.guide, touched: new Set(), picks: new Map(),
    step: opts.step || 0, seen: server.guide ? (stored?.items?.length ? 4 : 3) : opts.step || 0, errors: {}, fields: new Map(), notices: [], leaving: false, adv: false,
    opts, watch: { draft: null, outline: null, sample: null }, fail: { draft: "", outline: "", sample: "" }, since: {}, timer: 0, alive: true,
    docTab: 0, onGuide: false, sampleAt: "", pagesLine: "", pagesTried: false, narrow: matchMedia(NARROW).matches || inApp(),
    items: [], mode: stored?.mode || (closed ? "closed" : "open"), outBase: stored?.version || 0, exempt: stored?.exempt || [],
    merging: 0, showNames: false, hidden: "", applied: "", tried: false, checkReport: null, checkFailed: null };
  S.items = (stored?.items || []).map((raw) => localItem(raw));
  for (const row of server.sources) if (!S.guide.sources[row.source]) S.guide.sources[row.source] = { role: row.role || "background", paths: [], skip: [] };
  S.guideSig = sig(S.guide);
  S.outSig = itemsSig(S);
  return S;
}

const inApp = () => document.documentElement.dataset.mode === "app";
const localItem = (raw) => ({ _k: ++uid, id: raw.id || "", kind: raw.kind || "topic", form: raw.form || "plain", title: raw.title || "",
  aliases: [...(raw.aliases || [])], about: raw.about || "", must: !!raw.must, hints: [...(raw.hints || [])], page: raw.page ?? null,
  doc: raw.doc ?? null, docs: [...(raw.docs || [])] });
const strip = (item) => {
  const out = { kind: item.kind, form: item.form, title: item.title.trim(), aliases: item.aliases, about: item.about, must: item.must, hints: item.hints };
  if (item.id) out.id = item.id;
  if (item.page) out.page = item.page;
  if (item.doc) out.doc = item.doc;
  return out;
};
const itemsSig = (S) => sig(S.items.map(strip));
const guideDirty = (S) => sig(S.guide) !== S.guideSig;
const outlineDirty = (S) => itemsSig(S) !== S.outSig;
const dirty = (S) => guideDirty(S) || outlineDirty(S);

function touch(S, path) {
  S.touched.add(path);
  clearError(S, path);
}

function applyDefaults(S, type) {
  if (!S.fresh) return;
  const defaults = typeOf(S.server, type)?.defaults;
  if (!defaults) return;
  for (const path of DEFAULTED) if (!S.touched.has(path)) put(S.guide, path, clone(get(defaults, path)));
  S.mode = typeOf(S.server, type)?.closed ? "closed" : "open";
}

// --- the wizard: dialog, step line, foot -------------------------------------------------------------------------

function openWizard(server, opts) {
  const S = newState(server, opts);
  if (opts.job) S.watch[opts.job.kind] = { id: opts.job.id };
  mount(S);
  if (opts.job) absorb(S, server);
  if (S.step === 3) enterOutline(S);
  return S;
}

function mount(S) {
  S.fields.clear();
  S.pane = h("div", { class: "wg-pane" });
  S.live = h("p", { class: "sr", role: "status", "aria-live": "polite", "data-key": "wg-live" });
  S.dialog = openDialog({
    title: "위키 만들기", wide: true, cls: "wg-dialog", body: [S.pane, S.live], footer: [],
    guard: () => askLeave(S), onClose: () => { S.alive = false; clearTimeout(S.timer); S.timer = 0; S.media?.removeEventListener("change", S.onMedia); },
    onSubmit: () => { if (S.step < 3 && !S.leaving) advance(S); },
  });
  S.alive = true;
  // Under 720 px the two panes of the trial build are tabs; the width is read again when the window changes.
  S.media = matchMedia(NARROW);
  S.onMedia = () => {
    const narrow = S.media.matches || inApp();
    if (narrow === S.narrow) return;
    S.narrow = narrow;
    if (S.step === 4 && S.alive) paint(S, false);
  };
  S.media.addEventListener("change", S.onMedia);
  S.foot = S.dialog.form.querySelector("footer");
  S.foot.classList.add("wg-foot");
  S.more = btn("더보기", () => {}, { kind: "small", glyph: "more", attrs: { "data-key": "wg-more" } });
  actionRow(S.foot, { primary: ".primary, .wg-back", secondary: ".wg-extra", more: S.more });
  paint(S, false);
  if (S.watch.draft || S.watch.outline || S.watch.sample) poll(S);
}

function askLeave(S) {
  if (!dirty(S)) return true;
  S.leaving = true;
  paintFoot(S);
  S.foot.querySelector("[data-key=wg-keep]")?.focus();
  return false;
}

function leave(S) {
  S.leaving = false;
  S.guideSig = sig(S.guide);
  S.outSig = itemsSig(S);
  S.dialog.close();
}

const stepOf = (path) => (["subject", "type", "goal", "audience"].includes(path) ? 0 : path.startsWith("sources") ? 1 : 2);

function paint(S, focus = true) {
  S.fields.clear();
  const steps = [stepOne, stepTwo, stepThree, stepFour, stepFive];
  fill(S.pane, stepLine(S), S.server.problems?.length && S.step === 0 ? callout("warn", S.server.problems.join(" "), { head: "가이드 파일에 문제가 있습니다" }) : null, steps[S.step](S));
  paintFoot(S);
  if (focus) {
    S.dialog.body.scrollTop = 0;
    S.pane.querySelector(".wg-heading")?.focus({ preventScroll: true });
  }
}

const stepNames = (S) => (S.items.length > 0 || S.step === 4 ? [...STEPS, STEP_TEST] : STEPS);

function stepLine(S) {
  const names = stepNames(S);
  return h("ol", { class: "wg-steps", "aria-label": "단계" }, names.map((name, i) => {
    const inner = [h("span", { class: "wg-no" }, String(i + 1)), h("span", { class: "wg-of" }, `/${names.length}`), " ", h("span", { class: "wg-name" }, name)];
    const here = i === S.step;
    return h("li", { class: `wg-step${here ? " here" : ""}`, "aria-current": here ? "step" : null },
      i <= S.seen && !here ? h("button", { type: "button", class: "wg-stepbtn", "data-key": `wg-step-${i + 1}`, onclick: () => go(S, i) }, inner)
        : h("span", { class: "wg-stepin" }, inner));
  }));
}

function go(S, step) {
  if (step === S.step) return;
  if (step === 4 && (guideDirty(S) || outlineDirty(S))) { finishOutline(S); return; }
  if (step >= 3 && guideDirty(S)) { advanceTo(S, step); return; }
  S.step = step;
  S.seen = Math.max(S.seen, step);
  paint(S);
  if (step === 3) enterOutline(S);
}

function paintFoot(S) {
  const foot = S.foot;
  foot.replaceChildren();
  if (S.leaving) {
    foot.classList.add("asking");
    foot.append(h("p", { class: "wg-leave", role: "alert" }, LEAVE),
      btn("계속 고치기", () => { S.leaving = false; paintFoot(S); }, { kind: "wg-back", attrs: { "data-key": "wg-keep", autofocus: true } }),
      btn("저장하지 않고 닫기", () => leave(S), { kind: "danger wg-back", attrs: { "data-key": "wg-discard" } }));
    return;
  }
  foot.classList.remove("asking");
  if (S.step === 4) { footFive(S); return; }
  const last = S.step === 3;
  const withItems = S.items.length > 0;
  const closed = S.mode === "closed";
  const back = S.step > 0 ? btn("뒤로", () => go(S, S.step - 1), { attrs: { "data-key": "wg-back" }, kind: "wg-back" }) : null;
  const cancel = btn("취소", () => { if (askLeave(S)) S.dialog.close(); }, { attrs: { "data-key": "wg-cancel" } });
  const label = !last ? "다음" : !closed && !withItems ? "개요 없이 시작" : "개요 확정";
  const next = btn(label, (event) => busy(event.currentTarget, () => (last ? finishOutline(S) : advance(S))),
    { kind: "primary", attrs: { "data-key": last ? "wg-confirm" : "wg-next" } });
  foot.append(cancel, ...[back, S.more, next].filter(Boolean));
  const first = foot.querySelector(".wg-back, .primary");
  foot.insertBefore(S.more, first);
  S.more.removeAttribute("hidden");
}

// --- the wizard: fields ----------------------------------------------------------------------------------------------

function showError(S, path, message) {
  S.errors[path] = message;
  const f = S.fields.get(path);
  if (!f) return;
  f.err.textContent = message || "";
  f.err.hidden = !message;
  if (message) f.control.setAttribute("aria-invalid", "true");
  else f.control.removeAttribute("aria-invalid");
}
function clearError(S, path) {
  if (S.errors[path]) showError(S, path, "");
}

function focusField(S, path) {
  const hit = [...S.fields.keys()].filter((k) => path === k || path.startsWith(`${k}.`)).sort((a, b) => b.length - a.length)[0];
  if (!hit) return false;
  S.fields.get(hit).control.focus();
  return true;
}

// Takes the person to the field a refusal names, on whatever step it is.
function toField(S, path, message) {
  const step = stepOf(path);
  S.errors[path] = message;
  if (ADVANCED.has(path)) S.adv = true;
  if (S.step !== step) { S.step = step; paint(S); } else paint(S, false);
  if (!focusField(S, path)) S.pane.querySelector(".wg-heading")?.focus();
}

function field(S, path, label, control, { help, chip } = {}) {
  const id = control.id || `wg-f${++uid}`;
  control.id = id;
  const err = h("p", { class: "error wg-err", id: `${id}-err`, role: "alert", hidden: true });
  const note = help ? h("p", { class: "help", id: `${id}-help` }, help) : null;
  control.setAttribute("aria-describedby", [note && `${id}-help`, `${id}-err`].filter(Boolean).join(" "));
  S.fields.set(path, { control, err });
  if (S.errors[path]) showError(S, path, S.errors[path]);
  return h("div", { class: "field wg-field", "data-path": path }, h("label", { for: id }, label, chip), control, note, err);
}

function chipFor(S, path) {
  const pick = S.picks.get(path);
  if (!pick) return null;
  return h("span", { class: "wg-ai" }, h("span", { class: "chip info" }, "AI 제안"),
    btn("되돌리기", () => { pick.undo(); S.picks.delete(path); paint(S, false); },
      { kind: "quiet small", attrs: { "data-key": `wg-undo-${path}`, "aria-label": `${pick.label} AI 제안 되돌리기` } }));
}

function textField(S, path, label, { max, key, help, area = false, rows } = {}) {
  const control = h(area ? "textarea" : "input", { type: area ? null : "text", class: "input", maxlength: max ? String(max) : null, autocomplete: "off",
    rows: area ? String(rows || 3) : null, "data-key": key, value: area ? null : get(S.guide, path) ?? "",
    oninput: (event) => { put(S.guide, path, event.target.value); touch(S, path); } }, area ? get(S.guide, path) ?? "" : null);
  return field(S, path, label, control, { help, chip: chipFor(S, path) });
}

function selectField(S, path, label, name, { key } = {}) {
  const list = enumList(S.server, name);
  const current = get(S.guide, path);
  const control = h("select", { "data-key": key, onchange: (event) => { put(S.guide, path, event.target.value); touch(S, path); paintHelp(); } },
    list.map((e) => h("option", { value: e.value, selected: e.value === current }, e.word)));
  const helpLine = h("p", { class: "help wg-enumhelp", "aria-live": "polite" });
  const all = list.filter((e) => e.help);
  const paintHelp = () => {
    helpLine.textContent = all.length ? all.map((e) => `${e.word}: ${e.help}`).join(" · ") : "";
  };
  paintHelp();
  const wrapper = field(S, path, label, control, { chip: chipFor(S, path) });
  if (all.length) wrapper.insertBefore(helpLine, wrapper.querySelector(".wg-err"));
  return wrapper;
}

function numberField(S, path, label, { min, max, key, help }) {
  const control = h("input", { type: "number", class: "input", min: String(min), max: String(max), inputmode: "numeric", "data-key": key,
    value: String(get(S.guide, path) ?? ""),
    oninput: (event) => { const n = event.target.value === "" ? "" : Number(event.target.value); put(S.guide, path, n); touch(S, path); } });
  return field(S, path, label, control, { help });
}

// A list of short words: chips, one input, Enter (or a comma) adds.
function chipEditor(S, { path, label, size, most, key, read, write, help }) {
  const list = h("ul", { class: "wg-chips", "aria-label": label });
  const paintChips = () => list.replaceChildren(...read().map((word) => h("li", { class: "chip edge" }, word,
    h("button", { type: "button", class: "chip-x", "aria-label": `${word} 삭제`, "data-key": `${key}-x ${word}`,
      onclick: () => { write(read().filter((w) => w !== word)); touch(S, path); paintChips(); input.focus(); } }, icon("x")))));
  const add = () => {
    const next = [...read()];
    for (const word of words(input.value)) {
      if (word.length > size) { showError(S, path, `${size}자 안으로 적어 주세요.`); return; }
      if (next.length >= most) { showError(S, path, `${most}개까지 쓸 수 있습니다.`); break; }
      if (!next.some((w) => keyOf(w) === keyOf(word))) next.push(word);
    }
    input.value = "";
    write(next);
    touch(S, path);
    paintChips();
  };
  const input = h("input", { type: "text", class: "input", maxlength: String(size * 4), autocomplete: "off", "aria-label": `${label} 추가`,
    placeholder: "적고 Enter", "data-key": `${key}-in`,
    onkeydown: (event) => { if (event.isComposing || event.keyCode === 229 || event.key !== "Enter") return; event.preventDefault(); add(); },
    onblur: () => { if (input.value.trim()) add(); } });
  paintChips();
  const control = h("div", { class: "wg-chipbox", tabindex: "-1" }, list, input);
  return field(S, path, label, control, { help: help || `${most}개까지`, chip: chipFor(S, path) });
}

function termsEditor(S) {
  const rows = h("div", { class: "wg-terms" });
  const use = () => S.guide.terms.use;
  const paintRows = () => rows.replaceChildren(...use().map((entry, i) => h("div", { class: "wg-term" },
    h("input", { type: "text", class: "input", maxlength: "40", value: entry.say, placeholder: "꼭 쓰는 말", "aria-label": `꼭 쓰는 말 ${i + 1}`,
      "data-key": `wg-say-${i}`, oninput: (event) => { entry.say = event.target.value; touch(S, "terms.use"); } }),
    h("span", { class: "wg-arrow", "aria-hidden": "true" }, "←"),
    h("input", { type: "text", class: "input", value: (entry.not || []).join(", "), placeholder: "대신 쓰지 않을 말 (쉼표로 구분)", "aria-label": `${i + 1}번째 말 대신 쓰지 않을 말`,
      "data-key": `wg-not-${i}`, oninput: (event) => { entry.not = words(event.target.value).slice(0, 10); touch(S, "terms.use"); } }),
    btn(null, () => { use().splice(i, 1); touch(S, "terms.use"); paintRows(); }, { kind: "quiet small iconbtn", glyph: "x", attrs: { "aria-label": `꼭 쓰는 말 ${i + 1} 지우기`, "data-key": `wg-say-x-${i}` } }))));
  paintRows();
  const control = h("div", { class: "wg-termbox", tabindex: "-1" }, rows,
    btn("+ 말 추가", () => { if (use().length >= 50) return; use().push({ say: "", not: [] }); paintRows(); rows.querySelector(".wg-term:last-child input")?.focus(); },
      { kind: "small", attrs: { "data-key": "wg-say-add" } }));
  return field(S, "terms.use", "꼭 쓰는 말", control, { help: "왼쪽 말을 쓰고, 오른쪽 말은 쓰지 않게 합니다.", chip: chipFor(S, "terms.use") });
}

// --- step 1 · 목적과 유형 ------------------------------------------------------------------------------------------------

function pickType(S, id) {
  S.guide.type = id;
  clearError(S, "type");
  S.touched.add("type");
  applyDefaults(S, id);
  paint(S, false);
  S.pane.querySelector(`[data-type="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
}

function typeCards(S) {
  const types = S.server.types;
  const chosen = types.findIndex((t) => t.id === S.guide.type);
  const cards = types.map((type, i) => h("div", { role: "radio", class: "wg-type", "aria-checked": String(i === chosen), tabindex: i === (chosen < 0 ? 0 : chosen) ? "0" : "-1",
    "data-type": type.id, "data-key": `wg-type-${type.id}`,
    onclick: () => pickType(S, type.id),
    onkeydown: (event) => {
      const all = [...event.currentTarget.parentElement.children];
      const at = all.indexOf(event.currentTarget);
      const move = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[event.key];
      if (move) {
        event.preventDefault();
        const to = all[(at + move + all.length) % all.length];
        for (const card of all) card.setAttribute("tabindex", card === to ? "0" : "-1");
        to.focus();
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        (event.key === "Home" ? all[0] : all[all.length - 1]).focus();
      } else if (event.key === " " || event.key === "Enter") {
        event.preventDefault();
        pickType(S, type.id);
      }
    } },
  h("span", { class: "wg-type-name" }, type.name), h("span", { class: "wg-type-text" }, type.text)));
  const label = h("span", { class: "wg-grouplabel", id: "wg-types-label" }, "유형", chipFor(S, "type"));
  const group = h("div", { class: "wg-types", role: "radiogroup", "aria-labelledby": "wg-types-label", tabindex: "-1" }, cards);
  const err = h("p", { class: "error wg-err", role: "alert", hidden: true });
  S.fields.set("type", { control: cards[Math.max(0, chosen)] || group, err });
  if (S.errors.type) showError(S, "type", S.errors.type);
  return h("div", { class: "wg-typebox" }, label, group, err);
}

function stepOne(S) {
  const audience = selectField(S, "audience", "읽는 사람", "audience", { key: "wg-audience" });
  return h("div", { class: "wg-step-body stack" },
    h("h3", { class: "wg-heading", tabindex: "-1", id: "wg-heading" }, "어떤 위키를 만들까요?"),
    typeCards(S),
    textField(S, "subject", "이 위키는 무엇에 관한 것인가요? *", { max: 200, key: "wg-subject", help: "한 문장으로 적어 주세요." }),
    textField(S, "goal", "이 위키로 무엇을 하려 하나요?", { max: 120, key: "wg-goal" }),
    audience,
    (S.fresh || S.watch.draft) && draftBlock(S));
}

function draftBlock(S) {
  const running = !!S.watch.draft;
  const blocked = hooks.blocked();
  const applied = S.draftLine;
  return h("section", { class: "wg-draft", "aria-label": "AI 초안" },
    h("div", { class: "row" },
      S.fresh && btn("AI가 가이드 초안 만들기", (event) => startDraft(S, event.currentTarget), { attrs: { "data-key": "wg-draft", disabled: running || !!blocked } }),
      running && btn("중지", () => stopJob(S, "draft"), { kind: "small", glyph: "stop", attrs: { "data-key": "wg-draft-stop" } })),
    running && h("p", { class: "wg-running", role: "status" }, glyph({ state: "running", since: S.since.draft || Date.now() }),
      "AI가 초안을 만드는 중입니다. 창을 닫아도 계속하고, 끝나면 알려 드립니다."),
    S.fresh && h("p", { class: "help" }, `${S.opts.fromPages ? "모델 호출 1회 · 문서 제목과 종류만 보냅니다" : "모델 호출 1회 · 문서 제목과 앞부분만 보냅니다"}${blocked ? ` · ${blocked}` : ""}`),
    S.fail.draft && callout("crit", S.fail.draft),
    applied && callout("info", applied.map((line) => h("p", null, line))));
}

async function startDraft(S, button) {
  const subject = S.guide.subject.trim();
  if (subject.length < 10) { toField(S, "subject", NEED_SUBJECT); return; }
  await busy(button, async () => {
    try {
      const names = Object.entries(S.guide.sources).filter(([, v]) => v.role !== "ignore").map(([name]) => name);
      const reply = await api("/wiki/guide/draft", "POST", { subject, sources: names, ...(S.opts.fromPages ? { from_pages: true } : {}) });
      watch(S, "draft", reply.id, "가이드 초안", "guide:draft");
    } catch (error) {
      if (error.code === "busy" && error.reply?.job) { watch(S, "draft", error.reply.job, "가이드 초안", "guide:draft"); return; }
      S.dialog.setError(error);
    }
  });
}

// --- the background jobs (draft, outline) ------------------------------------------------------------------------------

function watch(S, kind, id, title, target) {
  S.fail[kind] = "";
  S.watch[kind] = { id };
  S.since[kind] = Date.now();
  if (kind === "sample") S.sampleAt = S.server.sample?.made_at || "";
  added(app.state.id, { id, kind: "wiki_guide", title, target });
  S.dialog.setError(null);
  paint(S, false);
  poll(S);
}

function poll(S) {
  if (S.timer || !S.alive) return;
  const tick = async () => {
    S.timer = 0;
    if (!S.alive) return;
    let got = null;
    try { got = await readGuide(); } catch { /* try again */ }
    if (!S.alive) return;
    if (got) absorb(S, got);
    if (S.watch.draft || S.watch.outline || S.watch.sample) S.timer = setTimeout(tick, POLL);
  };
  S.timer = setTimeout(tick, POLL);
}

function absorb(S, got) {
  let changed = false;
  for (const kind of ["draft", "outline", "sample"]) {
    const mark = S.watch[kind];
    if (!mark) continue;
    const job = got.jobs?.[kind];
    if (job && job.id === mark.id && job.running) continue;
    if (job && job.id !== mark.id) { S.watch[kind] = null; changed = true; continue; }   // another job took its place
    S.watch[kind] = null;
    changed = true;
    // a job the person already opened in the job list is gone from it, its answer is in the files
    const left = !job && (kind === "draft" ? got.draft && got.draft.made_at !== S.applied
      : kind === "sample" ? !!got.sample && got.sample.made_at !== S.sampleAt : !!got.proposal);
    if (!left && (!job || job.error || !job.result)) { S.fail[kind] = job?.error || "AI가 답을 내지 않았습니다. 다시 시도하세요."; continue; }
    S.server = { ...S.server, jobs: got.jobs, draft: got.draft, proposal: got.proposal, candidates: got.candidates, scale: got.scale, estimate: got.estimate,
      sample: got.sample, retrofit: got.retrofit };
    if (kind === "sample") S.docTab = 0;
    if (kind === "draft" && got.draft && got.draft.made_at !== S.applied) applyDraft(S, got.draft);
    if (kind === "outline") { S.hidden = ""; S.showNames = false; }
    refreshJobs(app.state.id);
  }
  if (changed) paint(S, false);
}

async function stopJob(S, kind) {
  const mark = S.watch[kind];
  if (!mark) return;
  S.watch[kind] = null;
  try { await api(`/ai/jobs/${encodeURIComponent(mark.id)}/cancel`, "POST", {}); } catch (error) { toast(error.message); }
  refreshJobs(app.state.id);
  toast("AI를 중지했습니다.");
  paint(S, false);
}

// The proposal of the draft fills the form unsaved; every field keeps what it was, so that 되돌리기 is exact.
function applyDraft(S, draft) {
  S.applied = draft.made_at;
  const f = draft.fields || {};
  let count = 0;
  const pick = (path, label, undo) => { S.picks.set(path, { label, undo }); S.touched.add(path); count += 1; };
  if (f.type && typeOf(S.server, f.type)) {
    const before = S.guide.type;
    S.guide.type = f.type;
    applyDefaults(S, f.type);
    pick("type", "유형", () => { S.guide.type = before; applyDefaults(S, before || "rules"); });
  }
  if (f.audience && enumList(S.server, "audience").some((e) => e.value === f.audience)) {
    const before = S.guide.audience;
    S.guide.audience = f.audience;
    pick("audience", "읽는 사람", () => { S.guide.audience = before; });
  }
  for (const name of ["include", "exclude"]) {
    if (!f[name]?.length) continue;
    const before = clone(S.guide[name]);
    const next = [...before];
    for (const word of f[name]) if (next.length < 30 && !next.some((w) => keyOf(w) === keyOf(word))) next.push(word);
    S.guide[name] = next;
    pick(name, name === "include" ? "다룰 주제" : "다루지 않을 주제", () => { S.guide[name] = before; });
  }
  if (f.terms_use?.length) {
    const before = clone(S.guide.terms.use);
    const next = clone(before);
    for (const entry of f.terms_use) if (next.length < 50 && !next.some((e) => keyOf(e.say) === keyOf(entry.say))) next.push({ say: entry.say, not: entry.not || [] });
    S.guide.terms.use = next;
    pick("terms.use", "꼭 쓰는 말", () => { S.guide.terms.use = before; });
  }
  for (const [name, role] of Object.entries(f.roles || {})) {
    const entry = S.guide.sources[name];
    if (!entry || entry.role === role) continue;
    const before = entry.role;
    entry.role = role;
    pick(`sources.${name}.role`, `${name}의 역할`, () => { entry.role = before; });
  }
  S.draftLine = [count ? `AI가 ${num(count)}곳을 채웠습니다. 아직 저장하지 않았고, 칸마다 되돌릴 수 있습니다.` : "AI 초안에서 바꿀 곳이 없었습니다.",
    ...(draft.notices || [])];
}

// --- step 2 · 자료 ---------------------------------------------------------------------------------------------------

const sourcesSig = (guide) => sig(guide?.sources || {});

function stepTwo(S) {
  const rowsBox = h("ul", { class: "wg-sources" });
  const liveLine = h("p", { class: "wg-live-line", "aria-live": "polite" });
  const paintLive = () => {
    const chosen = S.server.sources.filter((row) => (S.guide.sources[row.source]?.role || row.role) !== "ignore");
    const documents = chosen.reduce((sum, row) => sum + (Number(row.documents) || 0), 0);
    const est = S.server.estimate;
    const exact = est && S.server.guide && sourcesSig(S.guide) === sourcesSig(S.server.guide);
    liveLine.textContent = exact
      ? `읽을 문서 ${num(documents)}개 · 가이드와 관련 있는 부분 약 ${num(est.parts_lens)}개 (전체 ${num(est.parts)}개)`
      : `읽을 문서 ${num(documents)}개 · 관련 있는 부분 수는 가이드를 저장하면 알려 드립니다`;
  };
  const paintRows = () => {
    rowsBox.replaceChildren(...S.server.sources.map((row) => sourceRow(S, row, paintLive)));
    paintLive();
  };
  paintRows();
  const checkBox = h("div", { class: "wg-checked" });
  if (S.checkReport) checkBox.append(mountCheck(S, S.checkReport, paintRows));
  if (S.checkFailed) checkBox.append(callout("crit", S.checkFailed));
  const names = () => S.server.sources.filter((row) => S.guide.sources[row.source]?.role !== "ignore").map((row) => row.source);
  const connection = app.state.status?.ai?.label || "설정한 AI 연결";
  return h("div", { class: "wg-step-body stack" },
    h("h3", { class: "wg-heading", tabindex: "-1", id: "wg-heading" }, "어떤 자료를 읽을까요?"),
    S.server.sources.length ? rowsBox : h("p", { class: "help" }, "읽을 문서가 있는 자료가 없습니다. 자료를 동기화한 뒤에 다시 여세요."),
    liveLine,
    h("div", { class: "row wg-checkbar" },
      btn("자료 점검하기", (event) => busy(event.currentTarget, async () => {
        S.checkFailed = null;
        try {
          S.checkReport = await api("/wiki/limits/check", "POST", { sources: names() });
          fill(checkBox, mountCheck(S, S.checkReport, paintRows));
        } catch (error) {
          S.checkReport = null;
          S.checkFailed = error.message;
          fill(checkBox, callout("crit", error.message));
        }
      }), { kind: "small", attrs: { "data-key": "wg-check", disabled: !S.server.sources.length } }),
      btn("위키 만들기 한계", () => { openLimits(app, { sources: names() }); reopenAfter(() => mount(S)); }, { kind: "quiet small", attrs: { "data-key": "wg-limits" } }),
      h("span", { class: "help" }, "모델을 쓰지 않고, 빠지거나 일부만 읽히는 문서를 미리 찾습니다.")),
    checkBox,
    h("p", { class: "help" }, CONSENT(connection)));
}

function mountCheck(S, report, repaint) {
  const entry = (source) => S.guide.sources[source] || (S.guide.sources[source] = { role: "background", paths: [], skip: [] });
  return sourceCheck(app, report, {
    onExclude: ({ source, path }) => {
      const skip = entry(source).skip;
      const glob = path.replace(/[*?[\]]/g, "[$&]");
      if (skip.includes(glob)) return;
      if (skip.length >= 20) throw new Error("빼는 경로는 자료마다 20개까지입니다. '자세히'에서 정리하세요.");
      skip.push(glob);
      touch(S, `sources.${source}.skip`);
      repaint();
    },
    onAuthoritative: (source) => {
      entry(source).role = "authoritative";
      touch(S, `sources.${source}.role`);
      repaint();
    },
  });
}

function sourceRow(S, row, paintLive) {
  const name = row.source;
  const entry = S.guide.sources[name] || (S.guide.sources[name] = { role: row.role || "background", paths: [], skip: [] });
  const rolePath = `sources.${name}.role`;
  const id = `wg-role-${++uid}`;
  const select = h("select", { id, "data-key": `wg-role-${name}`, "aria-label": `${name} 역할`, onchange: (event) => { entry.role = event.target.value; touch(S, rolePath); paintLive(); } },
    enumList(S.server, "role").map((e) => h("option", { value: e.value, selected: e.value === entry.role }, e.word)));
  S.fields.set(rolePath, { control: select, err: h("p", { hidden: true }) });
  const list = (key, label, help) => {
    const path = `sources.${name}.${key}`;
    const area = h("textarea", { class: "input", rows: "3", "aria-label": `${name} ${label}`, "data-key": `wg-${key}-${name}`, value: null,
      oninput: (event) => { entry[key] = lines(event.target.value).slice(0, 20); touch(S, path); } }, entry[key].join("\n"));
    return field(S, path, label, area, { help });
  };
  return h("li", { class: "wg-src", "data-source": name },
    h("div", { class: "wg-src-head" },
      h("span", { class: "wg-src-name" }, name),
      h("span", { class: "help wg-src-n" }, `문서 ${num(Number(row.documents) || 0)}개${row.related !== null && row.related !== undefined ? ` · 관련 부분 ${num(row.related)}개` : ""}`),
      h("span", { class: "wg-src-role" }, select, chipFor(S, rolePath))),
    h("details", { class: "wg-more" }, summary("자세히"),
      list("paths", "읽을 경로", "한 줄에 하나, 글롭(예: policy/*.md). 비우면 모두 읽습니다."),
      list("skip", "읽지 않을 경로", "한 줄에 하나. 위 경로보다 먼저 적용됩니다.")));
}

// --- step 3 · 특징 ---------------------------------------------------------------------------------------------------

function stepThree(S) {
  const g = S.guide;
  const maskBox = h("fieldset", { class: "wg-mask", tabindex: "-1" }, h("legend", null, "가릴 것"),
    S.server.masks.map((mask) => h("label", { class: "check" },
      h("input", { type: "checkbox", value: mask.value, checked: g.mask.includes(mask.value), "data-key": `wg-mask-${mask.value}`,
        onchange: (event) => { g.mask = event.target.checked ? [...g.mask, mask.value] : g.mask.filter((v) => v !== mask.value); touch(S, "mask"); } }),
      mask.word)),
    h("p", { class: "help" }, MASK_COPY));
  S.fields.set("mask", { control: maskBox, err: h("p", { hidden: true }) });
  const date = h("input", { type: "date", class: "input", value: g.character.as_of || "", "data-key": "wg-as-of",
    oninput: (event) => { g.character.as_of = event.target.value || null; touch(S, "character.as_of"); } });
  return h("div", { class: "wg-step-body stack" },
    h("h3", { class: "wg-heading", tabindex: "-1", id: "wg-heading" }, "어떤 특징으로 정리할까요?"),
    h("section", { class: "wg-group", "aria-labelledby": "wg-g1" }, h("h4", { id: "wg-g1" }, "깊이와 분량"),
      selectField(S, "character.depth", "깊이", "depth", { key: "wg-depth" }),
      selectField(S, "character.length", "문서 길이", "length", { key: "wg-length" }),
      numberField(S, "character.page_cap", "문서 수 한도", { min: 1, max: 2000, key: "wg-page-cap", help: "이보다 많은 문서는 만들지 않습니다." })),
    h("section", { class: "wg-group", "aria-labelledby": "wg-g2" }, h("h4", { id: "wg-g2" }, "말투와 낱말"),
      selectField(S, "character.tone", "말투", "tone", { key: "wg-tone" }),
      selectField(S, "character.language", "언어", "language", { key: "wg-language" }),
      termsEditor(S),
      chipEditor(S, { path: "terms.forbid", label: "쓰지 않는 말", size: 40, most: 30, key: "wg-forbid", read: () => g.terms.forbid, write: (v) => { g.terms.forbid = v; } })),
    h("section", { class: "wg-group", "aria-labelledby": "wg-g3" }, h("h4", { id: "wg-g3" }, "다룰 것"),
      chipEditor(S, { path: "include", label: "다룰 주제", size: 40, most: 30, key: "wg-include", read: () => g.include, write: (v) => { g.include = v; } }),
      chipEditor(S, { path: "exclude", label: "다루지 않을 주제", size: 40, most: 30, key: "wg-exclude", read: () => g.exclude, write: (v) => { g.exclude = v; } })),
    h("details", { class: "wg-group wg-adv", open: S.adv, ontoggle: (event) => { S.adv = event.currentTarget.open; } }, summary("고급"),
      textField(S, "name", "가이드 이름", { max: 60, key: "wg-name" }),
      textField(S, "audience_note", "읽는 사람 덧붙임", { max: 120, key: "wg-audience-note" }),
      selectField(S, "character.group_by", "문서 단위", "group_by", { key: "wg-group-by" }),
      selectField(S, "character.evidence", "근거 엄격도", "evidence", { key: "wg-evidence" }),
      numberField(S, "character.quote_chars", "인용 길이(글자)", { min: 0, max: 300, key: "wg-quote" }),
      selectField(S, "character.unknown", "모를 때", "unknown", { key: "wg-unknown" }),
      selectField(S, "character.conflict", "자료가 다를 때", "conflict", { key: "wg-conflict" }),
      field(S, "character.as_of", "기준일", date, { help: "이 날짜 뒤의 내용은 쓰지 않습니다. 비우면 정하지 않습니다." }),
      maskBox,
      selectField(S, "character.links", "관련 링크", "links", { key: "wg-links" }),
      selectField(S, "character.naming", "이름 짓기", "naming", { key: "wg-naming" }),
      selectField(S, "character.read_scope", "읽는 범위", "read_scope", { key: "wg-read-scope" }),
      textField(S, "notes", "덧붙일 말", { max: 300, area: true, rows: 3, key: "wg-notes", help: "AI에게 줄 말입니다. 이 글은 지침을 바꾸지 못하고, 쓰는 방식에만 쓰입니다." })));
}

// --- saving the guide --------------------------------------------------------------------------------------------------

function cleanGuide(S) {
  const g = clone(S.guide);
  g.name = (g.name || "").trim() || typeOf(S.server, g.type)?.name || "위키 가이드";
  g.subject = (g.subject || "").trim();
  g.terms.use = g.terms.use.filter((e) => e.say.trim()).map((e) => ({ say: e.say.trim(), not: (e.not || []).filter(Boolean) }));
  for (const key of ["page_cap", "quote_chars"]) g.character[key] = Number(g.character[key]);
  g.character.as_of = g.character.as_of || null;
  return g;
}

async function refreshServer(S) {
  const fresh = await readGuide();
  S.server = { ...S.server, ...fresh, draft: S.server.draft };
  return fresh;
}

// Validates what the person can see, then saves: true when the guide is saved and the wizard may go on.
async function saveGuide(S) {
  const g = S.guide;
  if (!g.type) { toField(S, "type", NEED_TYPE); return false; }
  if (g.subject.trim().length < 10) { toField(S, "subject", NEED_SUBJECT); return false; }
  if (!Number.isInteger(Number(g.character.page_cap)) || g.character.page_cap < 1 || g.character.page_cap > 2000) { toField(S, "character.page_cap", "1에서 2000 사이의 수를 적어 주세요."); return false; }
  if (!Number.isInteger(Number(g.character.quote_chars)) || g.character.quote_chars < 0 || g.character.quote_chars > 300) { S.adv = true; toField(S, "character.quote_chars", "0에서 300 사이의 수를 적어 주세요."); return false; }
  try {
    const reply = await api("/wiki/guide", "PUT", { guide: cleanGuide(S), base_version: S.version });
    S.guide = reply.guide;
    for (const row of S.server.sources) if (!S.guide.sources[row.source]) S.guide.sources[row.source] = { role: row.role || "background", paths: [], skip: [] };
    S.version = reply.version;
    S.guideSig = sig(S.guide);
    S.fresh = false;
    S.notices = reply.notices || [];
    S.dialog.setError(null);
    S.errors = {};
    S.server.guide = clone(S.guide);
    try { await refreshServer(S); S.server.guide = clone(S.guide); } catch { /* the estimate is missing, the guide is saved */ }
    return true;
  } catch (error) {
    if (error.code === "bad_guide" && error.reply?.field) { toField(S, error.reply.field, error.message); return false; }
    if (error.code === "stale") {
      try { const fresh = await refreshServer(S); S.version = fresh.version; } catch { /* below */ }
      S.dialog.setError(new Error("다른 곳에서 가이드가 먼저 바뀌었습니다. 새 판을 불러왔습니다. 고친 내용을 확인하고 '다음'을 다시 누르면 지금 내용으로 저장합니다."));
      return false;
    }
    S.dialog.setError(error);
    return false;
  }
}

// 다음: step 1 and 2 check and go on; step 3 saves.
async function advance(S) {
  if (S.step === 0) {
    if (!S.guide.type) { toField(S, "type", NEED_TYPE); return; }
    if (S.guide.subject.trim().length < 10) { toField(S, "subject", NEED_SUBJECT); return; }
  }
  if (S.step === 2) {
    if (!(await saveGuide(S))) return;
  }
  S.step += 1;
  S.seen = Math.max(S.seen, S.step);
  paint(S);
  if (S.step === 3) enterOutline(S);
}

async function advanceTo(S, step) {
  if (!(await saveGuide(S))) return;
  S.step = step;
  S.seen = Math.max(S.seen, step);
  paint(S);
  if (step === 3) enterOutline(S);
}

// --- step 4 · 개요 ---------------------------------------------------------------------------------------------------

const formsOf = (S) => {
  const allowed = new Set([...(typeOf(S.server, S.guide.type)?.forms || []), ...Object.keys(S.guide.forms || {}), "plain"]);
  return S.server.forms.filter((f) => allowed.has(f.id));
};
const formName = (S, id) => S.server.forms.find((f) => f.id === id)?.name || id;
const kindOfForm = (S, id, fallback) => { const k = S.server.forms.find((f) => f.id === id)?.kind; return k && k !== "any" ? k : fallback; };
function newItem(S, extra = {}) {
  const form = extra.form || formsOf(S)[0]?.id || "plain";
  return localItem({ kind: extra.kind || kindOfForm(S, form, "topic"), form, ...extra });
}
const cap = (S) => Number(S.guide.character.page_cap) || 2000;

function enterOutline(S) {
  // A guide made for a wiki that has pages: the outline starts as those pages (no model), unsaved, for the person to prune.
  if (S.opts.fromPages && !S.items.length && !S.pagesTried && !S.server.outline?.items?.length) { S.pagesTried = true; fromPages(S); return; }
  if (S.guide.character.group_by === "document" && !S.items.length && !S.tried) { S.tried = true; fromDocuments(S); }
  if (S.opts.propose && !S.watch.outline && !S.proposed) { S.proposed = true; startPropose(S); }
}

function stepFour(S) {
  const closed = S.mode === "closed";
  const byDocument = S.guide.character.group_by === "document";
  const proposal = S.server.proposal;
  const head = closed ? `닫힌 개요 · ${num(S.items.length)}개 / 한도 ${num(cap(S))}`
    : `이 밖의 문서도 자료에서 나오면 만듭니다 (한도 ${num(cap(S))})`;
  const planning = S.server.scale?.planning_calls;
  const est = estimateLines(S.server.estimate);
  const running = !!S.watch.outline;
  const blocked = hooks.blocked();
  return h("div", { class: "wg-step-body stack" },
    h("h3", { class: "wg-heading", tabindex: "-1", id: "wg-heading" }, byDocument ? "문서마다 한 문서" : "어떤 문서를 만들까요?"),
    S.notices.length > 0 && callout("info", S.notices.map((n) => h("p", null, n))),
    S.pagesLine && callout("info", S.pagesLine),
    h("p", { class: "wg-outline-head", "aria-live": "polite" }, head),
    !closed && h("p", { class: "help" }, "개요는 없어도 됩니다. 없으면 자료에서 나온 이름으로 문서를 만듭니다."),
    h("div", { class: "wg-plan" },
      !byDocument && h("p", { class: "wg-line" }, `개요 제안: 모델 호출 ${planning > 1 ? `1~${num(planning)}` : "1~3"}회`),
      S.server.scale?.words && h("p", { class: "wg-scale-words" }, S.server.scale.words),
      S.server.scale?.warning && callout("warn", S.server.scale.warning),
      est.length > 0 && h("p", { class: "help" }, `저장한 가이드로 만들면: ${est.join(" · ")}`)),
    byDocument ? h("div", { class: "row" }, btn("문서 목록 다시 가져오기", (event) => busy(event.currentTarget, () => fromDocuments(S)), { kind: "small", attrs: { "data-key": "wg-arrow-docs" } }))
      : h("div", { class: "row" },
        btn("개요 제안 받기", (event) => startPropose(S, event.currentTarget), { attrs: { "data-key": "wg-propose", disabled: running || !!blocked } }),
        running && btn("중지", () => stopJob(S, "outline"), { kind: "small", glyph: "stop", attrs: { "data-key": "wg-propose-stop" } }),
        blocked && h("span", { class: "help" }, blocked)),
    running && h("p", { class: "wg-running", role: "status" }, glyph({ state: "running", since: S.since.outline || Date.now() }),
      "AI가 개요를 제안하는 중입니다. 창을 닫아도 계속하고, 끝나면 알려 드립니다."),
    S.fail.outline && callout("crit", S.fail.outline),
    proposal && S.hidden !== proposal.made_at && proposalPanel(S, proposal),
    outlineEditor(S));
}

function startPropose(S, button) {
  const run = async () => {
    try {
      const reply = await api("/wiki/outline/propose", "POST", {});
      watch(S, "outline", reply.id, "개요 제안", "guide:outline");
    } catch (error) {
      if (error.code === "busy" && error.reply?.job) { watch(S, "outline", error.reply.job, "개요 제안", "guide:outline"); return; }
      S.dialog.setError(error);
    }
  };
  return button ? busy(button, run) : run();
}

async function fromDocuments(S) {
  try {
    const reply = await api("/wiki/outline/from-documents", "POST", {});
    const have = new Set(S.items.map((i) => i.doc && `${i.doc.source}/${i.doc.path}`).filter(Boolean));
    for (const raw of reply.outline.items) {
      if (raw.doc && have.has(`${raw.doc.source}/${raw.doc.path}`)) continue;
      if (S.items.length >= cap(S)) break;
      S.items.push(localItem(raw));
    }
    S.mode = reply.outline.mode || S.mode;
    S.notices = reply.notices || [];
  } catch (error) {
    S.dialog.setError(error);
  }
  if (S.step === 3) paint(S, false);
}

async function fromPages(S) {
  try {
    const reply = await api("/wiki/outline/from-pages", "POST", {});
    let added = 0;
    for (const raw of reply.outline.items) {
      if (S.items.length >= cap(S)) break;
      S.items.push(localItem(raw));
      added += 1;
    }
    S.mode = reply.outline.mode || S.mode;
    S.notices = reply.notices || [];
    if (added) S.pagesLine = `지금 있는 문서 ${num(added)}개로 개요를 채웠습니다. 필요 없는 항목을 빼세요.`;
  } catch (error) {
    S.dialog.setError(error);
  }
  if (S.step === 3 && S.alive) paint(S, false);
}

function proposalPanel(S, proposal) {
  const have = new Set(S.items.flatMap((i) => [keyOf(i.title), ...i.aliases.map(keyOf)]));
  const fresh = (proposal.items || []).filter((item) => !have.has(keyOf(item.title)));
  const gone = S.items.length ? (proposal.diff?.gone || []).filter((t) => have.has(keyOf(t))) : [];
  const looked = proposal.looked?.words || (proposal.looked?.documents ? `문서 ${num(proposal.looked.documents)}개 중 ${num(proposal.looked.looked)}개의 제목·첫 부분을 보았습니다` : "");
  const add = (list) => {
    for (const item of list) {
      if (S.items.length >= cap(S)) break;
      S.items.push(localItem({ ...item, hints: (item.hints?.length ? item.hints : (item.docs || []).map((d) => `${d.source}/${d.path}`)).slice(0, 10) }));
    }
    paint(S, false);
  };
  return h("section", { class: "wg-proposal", "aria-label": "AI 개요 제안" },
    h("p", { class: "wg-line" }, `AI가 ${num((proposal.items || []).length)}개를 제안했습니다. ${looked}`),
    (proposal.notices || []).map((n) => h("p", { class: "help" }, n)),
    !S.items.length
      ? h("div", { class: "row" }, btn(`제안 ${num(fresh.length)}개 모두 넣기`, () => add(fresh), { attrs: { "data-key": "wg-add-all", disabled: !fresh.length } }))
      : [h("h4", null, `새 항목 후보 ${num(fresh.length)}`),
        fresh.length ? h("ul", { class: "wg-diff" }, fresh.map((item) => h("li", null, h("span", null, item.title),
          btn("넣기", () => add([item]), { kind: "small", attrs: { "data-key": `wg-add-${keyOf(item.title)}`, "aria-label": `${item.title} 개요에 넣기` } })))) : h("p", { class: "help" }, "새로 제안한 항목이 없습니다."),
        fresh.length > 1 && btn("모두 넣기", () => add(fresh), { kind: "small", attrs: { "data-key": "wg-add-all" } }),
        h("h4", null, `근거가 없어진 항목 ${num(gone.length)}`),
        gone.length ? h("ul", { class: "wg-diff" }, gone.map((title) => h("li", null, h("span", null, title), btn("빼기", () => {
          S.items = S.items.filter((i) => keyOf(i.title) !== keyOf(title));
          paint(S, false);
        }, { kind: "small", attrs: { "aria-label": `${title} 개요에서 빼기` } })))) : h("p", { class: "help" }, "빠진 항목이 없습니다.")],
    h("div", { class: "row" }, btn("제안 버리기", () => { S.hidden = proposal.made_at; paint(S, false); }, { kind: "quiet small", attrs: { "data-key": "wg-drop-proposal" } })));
}

function hintsLine(item) {
  const list = item.hints.length ? item.hints : item.docs.map((d) => `${d.source}/${d.path}`);
  if (item.doc) return `${item.doc.source}/${item.doc.path}`;
  if (!list.length) return "";
  return list.length > 1 ? `${list[0]} 외 ${list.length - 1}` : list[0];
}

function say(S, text) {
  S.live.textContent = "";
  setTimeout(() => { S.live.textContent = text; }, 30);
}

function move(S, from, to) {
  if (to < 0 || to >= S.items.length) return;
  const [item] = S.items.splice(from, 1);
  S.items.splice(to, 0, item);
  paint(S, false);
  S.pane.querySelector(`[data-key="wg-handle-${item._k}"]`)?.focus({ preventScroll: true });
  say(S, `${to + 1}번째로 옮김`);
}

function merge(S, from, into) {
  const a = S.items.find((i) => i._k === into), b = S.items.find((i) => i._k === from);
  if (!a || !b || a === b) return;
  const aliases = [...a.aliases];
  for (const name of [b.title, ...b.aliases]) {
    const text = name.trim().slice(0, 40);
    if (text && keyOf(text) !== keyOf(a.title) && !aliases.some((x) => keyOf(x) === keyOf(text)) && aliases.length < 10) aliases.push(text);
  }
  a.aliases = aliases;
  a.hints = [...new Set([...a.hints, ...b.hints])].slice(0, 10);
  a.must = a.must || b.must;
  S.items = S.items.filter((i) => i !== b);
  S.merging = 0;
  paint(S, false);
  S.pane.querySelector(`[data-key="wg-handle-${a._k}"]`)?.focus({ preventScroll: true });
  say(S, `'${b.title}'을 '${a.title}'에 합쳤습니다`);
}

function removeItem(S, item) {
  const at = S.items.indexOf(item);
  S.items.splice(at, 1);
  paint(S, false);
  (S.pane.querySelector(`[data-key="wg-handle-${S.items[Math.min(at, S.items.length - 1)]?._k}"]`) || S.pane.querySelector("[data-key=wg-add-item]"))?.focus({ preventScroll: true });
  say(S, `'${item.title || "새 항목"}'을 뺐습니다`);
}

function itemRow(S, item, i) {
  const n = S.items.length;
  const forms = formsOf(S);
  const options = forms.some((f) => f.id === item.form) ? forms : [...forms, ...S.server.forms.filter((f) => f.id === item.form)];
  const title = h("input", { type: "text", class: "input", maxlength: "40", value: item.title, "aria-label": `${i + 1}번째 문서 제목`, "data-key": `wg-title-${item._k}`,
    oninput: (event) => { item.title = event.target.value; clearError(S, `items.${i}.title`); } });
  const err = h("p", { class: "error wg-err", role: "alert", hidden: true });
  S.fields.set(`items.${i}.title`, { control: title, err });
  if (S.errors[`items.${i}.title`]) showError(S, `items.${i}.title`, S.errors[`items.${i}.title`]);
  const form = h("select", { "aria-label": `${i + 1}번째 문서 형식`, "data-key": `wg-form-${item._k}`, onchange: (event) => {
    item.form = event.target.value;
    item.kind = kindOfForm(S, item.form, item.kind);
  } }, options.map((f) => h("option", { value: f.id, selected: f.id === item.form }, f.name)));
  const must = h("button", { type: "button", class: "wg-must", "aria-pressed": String(item.must), "data-key": `wg-must-${item._k}`,
    "aria-label": `${item.title || "새 항목"} 꼭 필요`, onclick: (event) => { item.must = !item.must; event.currentTarget.setAttribute("aria-pressed", String(item.must)); } },
  icon("star"), h("span", null, "꼭 필요"));
  const handle = h("button", { type: "button", class: "wg-handle", "data-key": `wg-handle-${item._k}`,
    "aria-label": `${item.title || "새 항목"}: ${i + 1}번째. 순서는 Alt와 위·아래 화살표로 바꿉니다`,
    onkeydown: (event) => {
      if (!event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      move(S, i, i + (event.key === "ArrowUp" ? -1 : 1));
    } }, icon("menu"));
  const hints = hintsLine(item);
  const open = () => { S.merging = item._k; paint(S, false); S.pane.querySelector(`[data-key="wg-merge-pick-${item._k}"]`)?.focus(); };
  const mergeButton = btn("합치기", open, { kind: "small wg-inline", attrs: { "data-key": `wg-merge-${item._k}`, "aria-label": `${item.title || "새 항목"} 다른 항목에 합치기`, disabled: n < 2 } });
  const removeButton = btn(null, () => removeItem(S, item), { kind: "quiet small iconbtn wg-inline", glyph: "x", attrs: { "aria-label": `${item.title || "새 항목"} 빼기`, "data-key": `wg-remove-${item._k}` } });
  const more = btn("더 보기", (event) => openMenu(event.currentTarget, [
    { label: "위로", disabled: i === 0, onSelect: () => move(S, i, i - 1) },
    { label: "아래로", disabled: i === n - 1, onSelect: () => move(S, i, i + 1) },
    { label: "합치기", disabled: n < 2, onSelect: open },
    { label: "빼기", danger: true, onSelect: () => removeItem(S, item) }]),
  { kind: "quiet small wg-more-btn", menu: true, attrs: { "data-key": `wg-more-${item._k}`, "aria-label": `${item.title || "새 항목"} 더 보기` } });
  return h("li", { class: "wg-row", "data-key": `wg-row-${item._k}` },
    h("div", { class: "wg-row-main" }, handle, form, h("div", { class: "wg-row-title" }, title, err)),
    h("div", { class: "wg-row-side" }, must, hints && h("span", { class: "wg-hints help", title: hints }, hints), mergeButton, removeButton, more),
    S.merging === item._k && mergePanel(S, item));
}

function mergePanel(S, item) {
  const select = h("select", { "aria-label": `${item.title || "새 항목"}을 합칠 대상`, "data-key": `wg-merge-pick-${item._k}` },
    S.items.filter((o) => o !== item).map((o) => h("option", { value: String(o._k) }, o.title || "(제목 없음)")));
  return h("div", { class: "wg-merge", role: "group", "aria-label": "합칠 대상" },
    h("span", { class: "help" }, `'${item.title || "새 항목"}'의 제목은 별칭이 되고, 문서는 하나로 합칩니다. 합칠 대상:`), select,
    btn("합치기", () => merge(S, item._k, Number(select.value)), { kind: "small primary", attrs: { "data-key": `wg-merge-do-${item._k}` } }),
    btn("취소", () => { S.merging = 0; paint(S, false); S.pane.querySelector(`[data-key="wg-merge-${item._k}"]`)?.focus(); }, { kind: "small", attrs: { "data-key": "wg-merge-cancel" } }));
}

function outlineEditor(S) {
  const names = (S.server.candidates || []).filter((c) => !S.items.some((i) => keyOf(i.title) === keyOf(c.name)));
  const nameBox = S.showNames && names.length ? h("ul", { class: "wg-names", "aria-label": "자료에서 나온 이름" }, names.map((c) => h("li", null,
    h("span", null, `${c.name}`, h("span", { class: "help" }, ` · ${num(c.count)}곳`)),
    btn("추가", () => {
      if (S.items.length >= cap(S)) { toast(`문서는 ${num(cap(S))}개까지 둘 수 있습니다.`); return; }
      const kind = ["term", "rule", "topic"].includes(c.kind) ? c.kind : "topic";
      const form = formsOf(S).find((f) => f.kind === kind)?.id || "plain";
      S.items.push(newItem(S, { kind, form, title: c.name.replace(BAD_TITLE, " ").trim().slice(0, 40) }));
      paint(S, false);
    }, { kind: "small", attrs: { "aria-label": `${c.name} 개요에 추가` } })))) : null;
  return h("section", { class: "wg-editor", "aria-label": "개요" },
    h("div", { class: "row wg-editor-bar" },
      btn("+ 항목 추가", () => {
        if (S.items.length >= cap(S)) { toast(`문서는 ${num(cap(S))}개까지 둘 수 있습니다.`); return; }
        const item = newItem(S);
        S.items.push(item);
        paint(S, false);
        S.pane.querySelector(`[data-key="wg-title-${item._k}"]`)?.focus();
      }, { kind: "small", attrs: { "data-key": "wg-add-item" } }),
      names.length > 0 && btn(`자료에서 나온 이름 ${num(names.length)}개`, () => { S.showNames = !S.showNames; paint(S, false); },
        { kind: "small", attrs: { "data-key": "wg-names", "aria-expanded": String(S.showNames) } })),
    nameBox,
    S.items.length ? h("ol", { class: "wg-rows" }, S.items.map((item, i) => itemRow(S, item, i)))
      : h("p", { class: "help wg-empty", "data-key": "wg-empty" }, S.mode === "closed" ? NEED_ITEMS : "아직 항목이 없습니다."));
}

// "개요 확정" (closed or with items) saves the outline; an open outline without items just goes on to the summary.
async function finishOutline(S) {
  const withItems = S.items.length > 0;
  if (!withItems && S.mode === "closed") { showEmpty(S); return; }
  if (guideDirty(S) && !(await saveGuide(S))) return;
  if (withItems) {
    const bad = S.items.findIndex((i) => i.title.trim().length < 2);
    if (bad >= 0) { toField(S, `items.${bad}.title`, "문서 제목은 2자 이상이어야 합니다."); return; }
    try {
      const reply = await api("/wiki/outline", "PUT", { outline: { mode: S.mode, items: S.items.map(strip), exempt: S.exempt }, base_version: S.outBase });
      S.outBase = reply.version;
      S.items = reply.outline.items.map(localItem);
      S.outSig = itemsSig(S);
      S.notices = reply.notices || [];
    } catch (error) {
      if (error.code === "bad_outline" && error.reply?.field) { toField(S, error.reply.field, error.message); return; }
      if (error.code === "stale") {
        try { const fresh = await refreshServer(S); S.outBase = fresh.outline?.version || 0; } catch { /* below */ }
        S.dialog.setError(new Error("다른 곳에서 개요가 먼저 바뀌었습니다. 새 판을 불러왔습니다. 항목을 확인하고 다시 누르면 지금 내용으로 저장합니다."));
        return;
      }
      S.dialog.setError(error);
      return;
    }
  }
  S.guideSig = sig(S.guide);
  S.outSig = itemsSig(S);
  let fresh = null;
  try { fresh = await readGuide(); } catch (error) { S.dialog.setError(error); return; }
  hooks.reload();
  if (withItems) {   // step 5: the trial build
    S.server = { ...S.server, ...fresh, draft: S.server.draft };
    S.step = 4;
    S.seen = 4;
    S.said = "개요를 확정했습니다.";
    paint(S);
    return;
  }
  S.dialog.close();
  openSummary(fresh, { notice: "개요 없이 시작합니다. 자료에서 나온 이름으로 문서를 만듭니다." });
}

// --- step 5 · 시험 ---------------------------------------------------------------------------------------------------

const flagWords = (S, ids) => (ids || []).map((id) => S.server.flag_words?.[id] || id);

// "가이드 점검: 통과", the flags in words, or "확인 못 함" (the check gave no readable answer).
function checkWords(S, page) {
  const flags = page.flags || [];
  if (flags.length) return `가이드 점검: 맞지 않는 곳이 있음 — ${flagWords(S, flags).join(" · ")}`;
  return page.check?.guide === "pass" ? "가이드 점검: 통과" : "가이드 점검: 확인 못 함";
}

async function startSample(S, button, items) {
  await busy(button, async () => {
    try {
      const reply = await api("/wiki/sample", "POST", items ? { items } : {});
      watch(S, "sample", reply.id, "시험 빌드", "guide:sample");
    } catch (error) {
      if (error.code === "busy" && error.reply?.job) { watch(S, "sample", error.reply.job, "시험 빌드", "guide:sample"); return; }
      S.dialog.setError(error);
    }
  });
}

// One quick change: the server edits the knob, saves a new version of the guide and starts the sample again.
async function quickChange(S, change, button) {
  await busy(button, async () => {
    try {
      const reply = await api("/wiki/sample/quick", "POST", { change, base_version: S.version });
      S.guide = reply.guide;
      for (const row of S.server.sources) if (!S.guide.sources[row.source]) S.guide.sources[row.source] = { role: row.role || "background", paths: [], skip: [] };
      S.version = reply.version;
      S.guideSig = sig(S.guide);
      S.server.guide = clone(S.guide);
      if (S.server.sample) S.server.sample = { ...S.server.sample, stale: true };
      S.dialog.setError(null);
      watch(S, "sample", reply.id, "시험 빌드", "guide:sample");
    } catch (error) {
      if (error.code === "stale") {
        try {
          const fresh = await refreshServer(S);
          S.version = fresh.version;
          S.guide = clone(fresh.guide);
          S.guideSig = sig(S.guide);
        } catch { /* below */ }
        S.dialog.setError(new Error("다른 곳에서 가이드가 먼저 바뀌었습니다. 새 판을 불러왔습니다. 다시 눌러 주세요."));
        paint(S, false);
        return;
      }
      if (error.code === "busy" && error.reply?.job) { watch(S, "sample", error.reply.job, "시험 빌드", "guide:sample"); return; }
      S.dialog.setError(error);
    }
  });
}

function guidePane(S, sample, running) {
  const g = S.guide, type = typeOf(S.server, g.type);
  const blocked = hooks.blocked();
  const lines = [`${type?.name || g.type} · 읽는 사람: ${wordOf(S.server, "audience", g.audience)}`,
    `${wordOf(S.server, "tone", g.character.tone)} · ${wordOf(S.server, "length", g.character.length)}`,
    `근거: ${wordOf(S.server, "evidence", g.character.evidence)}`];
  const reading = sample?.reading;
  return h("div", { class: "wg-gpane stack" },
    h("p", { class: "wg-card-name" }, `${g.name} · 가이드 ${num(S.version)}판`),
    lines.map((line) => h("p", { class: "wg-line" }, line)),
    h("div", { class: "wg-quick", role: "group", "aria-label": "바꿔서 다시 써 보기" },
      QUICK.map(([key, word]) => btn(word, (event) => quickChange(S, key, event.currentTarget),
        { kind: "small", attrs: { "data-key": `wg-quick-${key}`, disabled: running || !!blocked } }))),
    h("p", { class: "help" }, "누르면 가이드를 바꿔 새 판으로 저장하고, 시험 문서만 다시 씁니다. 이미 읽은 부분은 다시 읽지 않습니다."),
    reading && h("p", { class: "help" }, `읽은 부분 ${num(reading.read || 0)}/${num(reading.parts || 0)}${reading.failed ? ` · 읽지 못한 부분 ${num(reading.failed)}` : ""} · 모델 호출 ${num(sample.calls || 0)}회`));
}

function docPane(S, page, i, shown) {
  const sentences = Object.entries(page.sentences || {});
  const documents = page.documents || [];
  return h("div", { class: "wg-doc stack", role: "tabpanel", id: `wg-panel-${i}`, "aria-labelledby": `wg-tab-${i}`, hidden: !shown, "data-key": `wg-doc-${i}` },
    h("pre", { class: "wg-pagetext", tabindex: "0", role: "region", "aria-label": `${page.title} 본문`, "data-scroll": `wg-pagetext-${i}` }, String(page.text || "")),
    h("p", { class: "wg-line wg-check", "data-key": `wg-check-${i}` }, checkWords(S, page)),
    page.check && !page.check.grounded && h("p", { class: "wg-line wg-check" }, "근거 점검: 문제가 있음"),
    sentences.length > 0 && h("ul", { class: "wg-sentences" }, sentences.map(([id, text]) => h("li", null, `${S.server.flag_words?.[id] || id}: ${text}`))),
    h("p", { class: "help" }, `쓴 메모 ${num(page.notes || 0)}개 · 문서 ${num(documents.length)}개${page.pending ? " · 다 쓰지 못한 문서입니다" : ""}`),
    documents.length > 0 && h("details", { class: "wg-names-more" }, summary(`근거로 쓴 문서 (${num(documents.length)})`),
      h("ul", null, documents.map((d) => h("li", null, h("span", { class: "wg-path" }, d))))));
}

function tabKeys(event) {
  const tabs = [...event.currentTarget.querySelectorAll('[role="tab"]')].filter((t) => t.getClientRects().length);
  const at = tabs.indexOf(document.activeElement);
  const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: tabs.length - 1 }[event.key];
  if (to === undefined || at < 0) return;
  event.preventDefault();
  const next = tabs[(to + tabs.length) % tabs.length];
  next.focus();
  next.click();
}

function stepFive(S) {
  const sample = S.server.sample, pages = sample?.pages || [];
  const running = !!S.watch.sample;
  const blocked = hooks.blocked();
  const changed = !!sample && (sample.stale || sample.outline_changed);
  const narrow = S.narrow;
  const onGuide = narrow && (S.onGuide || !pages.length);
  S.docTab = Math.min(S.docTab, Math.max(0, pages.length - 1));
  const pick = (guide, i) => { S.onGuide = guide; if (!guide) S.docTab = i; paint(S, false); S.pane.querySelector(`[role="tab"][aria-selected="true"]`)?.focus({ preventScroll: true }); };
  const tab = (id, label, selected, controls, onclick, key) => h("button", { type: "button", role: "tab", id, class: "wg-tab", "aria-selected": String(selected),
    "aria-controls": controls, tabindex: selected ? "0" : "-1", "data-key": key, onclick }, label);
  const tabs = h("div", { class: "wg-tablist", role: "tablist", "aria-label": narrow ? "시험 빌드" : "시험으로 쓴 문서", onkeydown: tabKeys },
    narrow && tab("wg-tab-guide", "가이드", onGuide, "wg-panel-guide", () => pick(true, 0), "wg-tab-guide"),
    pages.map((page, i) => tab(`wg-tab-${i}`, narrow ? `문서 ${i + 1}` : page.title, !onGuide && i === S.docTab, `wg-panel-${i}`, () => pick(false, i), `wg-tab-${i}`)));
  const guidePanel = h("section", { class: "wg-gpanel", id: "wg-panel-guide", hidden: narrow && !onGuide, "aria-label": "가이드 요약",
    role: narrow ? "tabpanel" : null, "aria-labelledby": narrow ? "wg-tab-guide" : null }, guidePane(S, sample, running));
  const result = sample && h("div", { class: `wg-sample${narrow ? " narrow" : ""}`, "data-key": "wg-sample" },
    (pages.length > 0 || narrow) && tabs,
    pages.map((page, i) => docPane(S, page, i, !onGuide && i === S.docTab)),
    guidePanel);
  const missing = sample?.missing || [];
  const first = !sample;
  return h("div", { class: "wg-step-body stack" },
    h("h3", { class: "wg-heading", tabindex: "-1", id: "wg-heading" },
      pages.length ? `${num(pages.length)}개 문서를 가이드대로 써 봤습니다. 이 정도면 될까요?` : "문서 몇 개를 먼저 써 볼까요?"),
    S.said && callout("info", S.said),
    h("section", { class: "wg-draft", "aria-label": "시험 빌드" },
      h("p", { class: "wg-line" }, `개요에서 문서 ${num(SAMPLE_ITEMS)}개를 골라 읽고, 쓰고, 점검합니다.`),
      h("p", { class: "help" }, `문서마다 읽을 부분은 ${num(SAMPLE_PARTS)}개까지이고, 이미 읽은 부분은 모델을 다시 부르지 않습니다. 위키 문서는 만들지 않고, 결과는 이 화면에만 보입니다.${blocked ? ` · ${blocked}` : ""}`),
      !changed && h("div", { class: "row" },
        btn(first ? "시험 빌드 시작" : "다시 시험 빌드", (event) => startSample(S, event.currentTarget), { attrs: { "data-key": "wg-sample-start", disabled: running || !!blocked } }),
        running && btn("중지", () => stopJob(S, "sample"), { kind: "small", glyph: "stop", attrs: { "data-key": "wg-sample-stop" } })),
      running && h("p", { class: "wg-running", role: "status" }, glyph({ state: "running", since: S.since.sample || Date.now() }),
        "시험 빌드 중입니다. 창을 닫아도 계속하고, 끝나면 알려 드립니다."),
      S.fail.sample && callout("crit", S.fail.sample),
      changed && callout("warn", h("p", null, sample.stale ? "가이드가 바뀌어 다시 써 봐야 합니다" : "개요가 바뀌어 다시 써 봐야 합니다"),
        { action: h("div", { class: "row" },
          btn("다시 써 보기", (event) => startSample(S, event.currentTarget), { kind: "small", attrs: { "data-key": "wg-sample-redo", disabled: running || !!blocked } }),
          running && btn("중지", () => stopJob(S, "sample"), { kind: "small", glyph: "stop", attrs: { "data-key": "wg-sample-stop" } })) })),
    missing.length > 0 && callout("warn", [h("p", null, "자료에서 근거를 찾지 못해 쓰지 않았습니다."),
      h("ul", { class: "wg-missing" }, missing.map((m) => h("li", null, m.title)))], { head: `쓰지 못한 문서 ${num(missing.length)}개` }),
    result,
    sample && !sample.stale && h("p", { class: "help" }, "시험 빌드에서 쓴 것은 다시 부르지 않습니다. 위키 문서는 전체 만들기를 누를 때 만듭니다."),
    running && h("p", { class: "help" }, "시험 빌드가 끝나면 전체 만들기를 누를 수 있습니다."));
}

function footFive(S) {
  const foot = S.foot;
  const running = !!S.watch.sample;
  const back = btn("뒤로", () => go(S, 3), { attrs: { "data-key": "wg-back" }, kind: "wg-back" });
  const cancel = btn("취소", () => { if (askLeave(S)) S.dialog.close(); }, { attrs: { "data-key": "wg-cancel" } });
  const skip = btn("건너뛰기", (event) => busy(event.currentTarget, () => toSummary(S)), { kind: "wg-back", attrs: { "data-key": "wg-sample-skip" } });
  const goAll = btn("이대로 전체 만들기", (event) => busy(event.currentTarget, () => toSummary(S)), { kind: "primary", attrs: { "data-key": "wg-sample-go", disabled: running } });
  foot.append(cancel, back, skip, goAll);
  foot.insertBefore(S.more, foot.querySelector(".wg-back, .primary"));
  S.more.removeAttribute("hidden");
}

// 건너뛰기 and 이대로 전체 만들기 both end at the summary: the build starts only when the person presses 시작 there.
async function toSummary(S) {
  let fresh = null;
  try { fresh = await readGuide(); } catch (error) { S.dialog.setError(error); return; }
  S.guideSig = sig(S.guide);
  S.outSig = itemsSig(S);
  S.dialog.close();
  hooks.reload();
  openSummary(fresh);
}

function showEmpty(S) {
  const empty = S.pane.querySelector("[data-key=wg-empty]");
  if (empty) { empty.classList.add("error"); empty.setAttribute("role", "alert"); }
  S.pane.querySelector("[data-key=wg-add-item]")?.focus();
  say(S, NEED_ITEMS);
}

// --- the build card: what a guided build says besides today's counts ------------------------------------------------

// `result` is the build's result; nodes for the guided part of the card (none for a build without a guide).
export function resultLines(result) {
  const g = result?.guide;
  const batches = Array.isArray(result?.batches) ? result.batches : [];
  const split = batches.length ? h("ul", { class: "wg-batch-result", "data-key": "wk-batches", "aria-label": "묶음별 결과" }, batches.map((b) => {
    const made = [["새 문서", b.pages?.new], ["고친 문서", b.pages?.updated]].filter(([, n]) => n > 0).map(([word, n]) => `${word} ${num(n)}`);
    return h("li", { "data-state": b.state }, [b.label, STATE_WORDS[b.state] || b.state, b.calls ? `호출 ${num(b.calls)}회` : "", ...made].filter(Boolean).join(" · "));
  })) : null;
  if (!g) return split ? [split] : [];
  const lists = (title, names, shown) => (names?.length ? h("details", { class: "wg-names-more" }, summary(title), h("ul", null, names.map((n) => h("li", null, n))),
    shown > names.length ? h("p", { class: "help" }, `외 ${num(shown - names.length)}개`) : null) : null);
  const rows = Array.isArray(result.not_done) ? result.not_done : [];
  const overCap = Array.isArray(g.over_cap) ? g.over_cap.length : Number(g.over_cap) || 0;
  return [
    split,
    h("p", { class: "wk-guide-line", "data-key": "wk-guide-flagged" }, `가이드에 맞지 않는 문서 ${num(g.flagged || 0)}`),
    h("div", { class: "row" }, btn("가이드 준수 점검", () => guideCheck(app, { changed: hooks.reload }),
      { kind: "small", attrs: { "data-key": "wg-check-built" } })),
    lists("가이드에 맞지 않는 문서 목록", g.flagged_titles, g.flagged || 0),
    h("p", { class: "wk-guide-line", "data-key": "wk-guide-unsupported" }, `근거가 없는 개요 항목 ${num(g.unsupported_items || 0)} (꼭 필요 ${num(g.must_missing || 0)})`),
    lists("근거가 없는 개요 항목 목록", g.unsupported_titles, g.unsupported_items || 0),
    g.off_outline > 0 && h("p", { class: "wk-guide-line", "data-key": "wk-guide-off" }, `개요에 없는 문서 ${num(g.off_outline)}`),
    overCap > 0 && h("p", { class: "wk-guide-line" }, `문서 수 한도를 넘어 만들지 않은 문서 ${num(overCap)}`),
    rows.length ? h("details", { class: "wg-notdone", "data-key": "wk-not-done" }, summary(`이번 빌드가 하지 못한 것 (${num(rows.length)})`),
      h("ul", { class: "wg-notdone-list" }, rows.slice(0, NOT_DONE_SHOWN).map((row) => h("li", null,
        h("span", { class: "wg-path" }, `${row.source}/${row.path}`), ` · ${REASONS[row.reason] || row.reason} · ${num(row.parts || 0)}부분`))),
      rows.length > NOT_DONE_SHOWN ? h("p", { class: "help" }, `외 ${num(rows.length - NOT_DONE_SHOWN)}개는 싣지 않았습니다.`) : null)
      : h("p", { class: "help" }, "이번 빌드가 하지 못한 것은 없습니다."),
  ].filter(Boolean);
}

// Parts are left, or a document was not read (not yet, or it failed): a build that goes on reads only those.
export function leftover(result) {
  const rows = Array.isArray(result?.not_done) ? result.not_done : [];
  return (Number(result?.parts?.left) || 0) > 0 || rows.some((row) => row.reason === "unread" || row.reason === "failed");
}

// "묶음 2/5 · label" while a batched build runs ("" otherwise).
export function batchWords(event) {
  const n = Number(event?.batch) || 0, m = Number(event?.batches) || 0;
  return n && m ? `묶음 ${num(Math.min(n, m))}/${num(m)}${event.label ? ` · ${event.label}` : ""}` : "";
}

// --- the info pane: 이 문서는 왜 있나 ---------------------------------------------------------------------------------

let kept = null;   // { id, at, server }: one look at the guide serves the pages opened within a minute

function frontOf(text) {
  const found = /^\uFEFF?---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/.exec(String(text || ""));
  const meta = {};
  if (!found) return meta;
  for (const line of found[1].split(/\r?\n/)) {
    const pair = /^(guide|guide_version|outline_item|form|guide_check|guide_flags):[ \t]*(.*)$/.exec(line);
    if (!pair) continue;
    let value = pair[2].trim();
    if (value.startsWith("[") && value.endsWith("]")) meta[pair[1]] = value.slice(1, -1).split(",").map((v) => v.trim().replace(/^['"]|['"]$/g, "")).filter(Boolean);
    else meta[pair[1]] = value.replace(/^['"]|['"]$/g, "");
  }
  return meta;
}

// Fills `box` for the page `found` ({text, sources}); empty for a page no guide wrote.
export async function paintWhy(box, found) {
  const meta = frontOf(found?.text);
  if (!meta.guide) { fill(box); box.hidden = true; return; }
  if (found.guide_review) {
    const review = found.guide_review;
    meta.guide_flags = review.flags;
    meta.guide_check = review.exempt ? "exempt" : review.flags.length ? "flagged" : review.model || review.built || "none";
  }
  const asked = found.path;
  box.dataset.for = asked;
  box.hidden = false;
  let server = kept && kept.id === app.state.id && Date.now() - kept.at < 60000 ? kept.server : null;
  if (!server) {
    try { server = await readGuide(); kept = { id: app.state.id, at: Date.now(), server }; } catch { fill(box); box.hidden = true; return; }
  }
  if (box.dataset.for !== asked) return;   // another page was opened meanwhile
  const guide = server.guide;
  if (!guide || guide.id !== meta.guide) { fill(box); box.hidden = true; return; }
  const item = meta.outline_item ? (server.outline?.items || []).find((i) => i.id === meta.outline_item) : null;
  const sources = Array.isArray(found.sources) ? [...new Set(found.sources.map((s) => s.source))] : [];
  const roles = server.sources.reduce((all, row) => ({ ...all, [row.source]: row.role }), {});
  const parts = [`가이드 '${guide.name}' ${meta.guide_version || guide.version}판`,
    item ? `개요 항목 '${item.title}'${item.must ? " (꼭 필요)" : ""}` : "개요에 없는 문서 (열린 개요)",
    meta.form && `형식: ${formName({ server }, meta.form)}`,
    sources.length && `자료 ${num(sources.length)}개(기준 ${num(sources.filter((s) => roles[s] === "authoritative").length)})에서 씀`,
    meta.guide_check === "exempt" ? "점검 제외" : meta.guide_check === "pass" ? "가이드 점검 통과" : meta.guide_check === "flagged" ? "가이드 점검: 맞지 않는 곳이 있음" : "가이드 점검 안 함"].filter(Boolean);
  const flags = (Array.isArray(meta.guide_flags) ? meta.guide_flags : []).map((id) => server.flag_words?.[id] || id);
  fill(box, h("h3", { class: "wk-ihead", id: "wk-why-head" }, "이 문서는 왜 있나"),
    h("p", { class: "wg-why", "data-key": "wk-why" }, parts.join(" · ")),
    Number(meta.guide_version) && Number(meta.guide_version) < guide.version ? h("p", { class: "help" }, "이 문서를 쓴 뒤 가이드가 바뀌었습니다.") : null,
    flags.length ? h("p", { class: "wg-why-flags" }, `맞지 않는 곳: ${flags.join(" · ")}`) : null,
    btn("가이드 준수 점검", () => guideCheck(app, { current: found.path, changed: hooks.reload }), { kind: "small" }));
  box.setAttribute("aria-labelledby", "wk-why-head");
}
