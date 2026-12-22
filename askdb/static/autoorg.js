// 자동 정리 (auto-organise): the ✨ menu of a sidebar, the progress and inbox lines, the review sheet of a proposal,
// the log with its undo, the marks (AI folder badge, lock, why) and the 설정 › 정리 card. The server side is
// askdb/web_autoorg.py; every request here is `${app.base()}/autoorg…`. Nothing from the server reaches the page as markup.
import { h, icon, fill, btn, busy, callout, confirmDialog, openDialog, openMenu, switchControl, toast, num, when, skeleton } from "./ui.js";
import { openStructure } from "./orgtree.js";
import { effortLabel } from "./models.js";

const UNDO_MS = 30000;  // how long "방금 N개를 정리했습니다 · 되돌리기" stays
const FAST_MS = 1000, SLOW_MS = 20000;
const NAMES = { chats: "대화", wiki: "위키", sources: "자료 분류", dashboards: "대시보드" };
const MODES = [["off", "끔", "자동 정리를 하지 않습니다. 직접 실행할 때만 제안을 만듭니다."],
  ["suggest", "제안만", "정리할 곳을 제안하고, 확인한 것만 옮깁니다."],
  ["auto", "자동", "알아서 옮기고, 언제든 되돌릴 수 있게 기록합니다."]];
const TRIGGERS = { first_answer: "첫 답변 후", note_saved: "노트 저장 후", after_sync: "동기화 후", periodic: "정기 정리", manual: "직접 실행", bootstrap: "구조 만들기" };
const OP_STATE = { done: "완료", undone: "되돌림", skipped: "건너뜀", failed: "실패" };
const AI_BADGE = "AI가 만든 폴더 · 이름 바꾸기/옮기기를 하면 직접 관리로 바뀝니다";
const PROMISE = "직접 옮기거나 고정한 항목은 다시 옮기지 않고, 비어 있는 AI 폴더 말고는 아무것도 지우지 않습니다. 모든 정리는 되돌릴 수 있습니다.";

let app = null;
const regs = new Map();    // tree -> { opts, slot, button }
const marks = new Map();   // tree -> the answer of /marks
const seen = new Map();    // tree -> the last batch this window already announced
const recent = new Map();  // tree -> { batch, text, until } while the undo line shows
const decos = new Map();   // tree -> [{ root, resolve }]
const watched = new WeakSet();
let store = { base: null, data: null };
let timer = null, fastUntil = 0, reviewing = false, cardLive = null;

const path = (suffix = "") => `${app.base()}/autoorg${suffix}`;
const call = (suffix, method = "GET", body) => app.api(path(suffix), method, body);
const say = (error) => toast(error?.message || String(error), { ms: 6000 });
const mode = (tree) => store.data?.trees?.[tree]?.mode || "suggest";
const inboxOf = (tree) => marks.get(tree)?.inbox ?? store.data?.inbox?.[tree] ?? 0;

// --- status polling -------------------------------------------------------------------------------

const running = () => Object.values(store.data?.status || {}).some((s) => s?.running);
const live = () => !!app?.state?.id && ([...regs.values()].some((r) => r.slot.isConnected) || !!cardLive?.isConnected);

function arm() {
  clearTimeout(timer);
  timer = setTimeout(poll, live() && (running() || Date.now() < fastUntil) ? FAST_MS : SLOW_MS);  // not live: only looks again later
}

async function poll() {
  try { if (live()) await load(); } catch (error) { /* the next round looks again */ }
  arm();
}

function reset() {
  store = { base: app.base(), data: null };
  marks.clear(); seen.clear(); recent.clear();
  for (const tree of regs.keys()) loadMarks(tree);
}

export async function load() {
  if (!app?.state?.id) return null;
  const base = app.base();
  if (store.base !== base) reset();
  const data = await app.api(`${base}/autoorg`);
  if (base !== app.base()) return null;
  ingest(data);
  return data;
}

function ingest(next) {
  const before = store.data;
  store.data = next;
  for (const tree of regs.keys()) {
    const was = before?.status?.[tree]?.running, now = next.status?.[tree]?.running;
    const last = next.last?.[tree];
    if (!seen.has(tree)) seen.set(tree, last?.batch ?? null);  // the first look is silent
    const fresh = last && last.batch !== seen.get(tree);
    if (fresh) {
      seen.set(tree, last.batch);
      if (!last.undone && (last.moved || last.created || last.structure)) announce(tree, last.batch, last.moved, last.created);
    }
    if (was && !now) { refreshTree(tree); loadMarks(tree); }
    if (was && !now && !fresh && next.pending?.[tree] && !reviewing) openReview(tree);
  }
  paintAll();
  cardLive?.dispatchEvent(new CustomEvent("ao-data"));
}

function look() { fastUntil = Date.now() + 5000; poll(); }
const refreshTree = (tree) => Promise.resolve(regs.get(tree)?.opts.refresh?.()).catch(() => {});

// --- the sidebar parts ----------------------------------------------------------------------------

// Registers a tree. Returns { slot }: put it under the sidebar header. `opts`:
//   button    the ✨ button (gets its label and aria-haspopup)
//   selected  () -> ids picked in the tree      refresh  () -> Promise, reads the tree again
//   empty     () -> true when there is no folder yet     inbox: false when the tree shows its own 미분류 row
//   legacy    { label, run } the older manual action, kept inside the menu
export function attach(given, tree, opts = {}) {
  app = given;
  const slot = h("div", { class: "ao-slot", "data-tree": tree, hidden: true });
  regs.set(tree, { opts, slot });
  const button = opts.button;
  button?.setAttribute("aria-haspopup", "menu");
  button?.setAttribute("aria-label", "정리 메뉴");
  button?.setAttribute("data-tip", "정리");
  if (!watched.has(window)) {
    watched.add(window);
    window.addEventListener("focus", () => { if (live()) { look(); for (const tree of regs.keys()) loadMarks(tree); } });
  }
  load().then(() => arm(), () => arm());
  loadMarks(tree);
  return { slot };
}

function paintAll() { for (const tree of regs.keys()) paintSlot(tree); }

function paintSlot(tree) {
  const reg = regs.get(tree);
  if (!reg) return;
  const data = store.data;
  const status = data?.status?.[tree], pending = data?.pending?.[tree], mine = recent.get(tree);
  const parts = [];
  if (status?.running) {
    const text = `정리 중 ${num(status.done || 0)}/${num(status.total || 0)}`;
    parts.push(h("div", { class: "ao-line ao-run" },
      h("span", { class: "spin", "aria-hidden": "true" }),
      h("span", { class: "ao-text", role: "status", "aria-live": "off" }, text, status.phase && h("span", { class: "ao-phase" }, ` · ${status.phase}`),
        status.waiting && h("span", { class: "ao-phase" }, ` · ${status.waiting}`)),
      btn("중지", () => cancel(tree), { kind: "quiet small", attrs: { "data-key": `ao-stop-${tree}`, "aria-label": "정리 중지" } })),
    // what the person makes, opens or changes meanwhile is never pulled into this run (autoorg.apply's snapshot)
    h("p", { class: "ao-note", "data-key": `ao-note-${tree}` }, "정리 중 · 새로 만든 항목은 이번 정리에서 제외됩니다"));
  } else if (pending?.guard) {
    parts.push(h("div", { class: "ao-line ao-pending ao-guard" }, icon("warn"),
      h("span", { class: "ao-text" }, "AI가 한 분류로만 묶었습니다"),
      btn("검토하기", () => openReview(tree), { kind: "small", attrs: { "data-key": `ao-review-${tree}` } })));
  } else if (pending) {
    parts.push(h("div", { class: "ao-line ao-pending" }, icon("spark"),
      h("span", { class: "ao-text" }, `정리 제안 ${num(pending.count)}개가 있습니다`),
      btn("검토하기", () => openReview(tree), { kind: "small", attrs: { "data-key": `ao-review-${tree}` } })));
  }
  if (mine && mine.until > Date.now()) {
    parts.push(h("div", { class: "ao-line ao-undo", role: "status", "aria-live": "polite" },
      h("span", { class: "ao-text" }, mine.text),
      btn("되돌리기", () => undo(tree, mine.batch), { kind: "small", attrs: { "data-key": `ao-undo-${tree}` } })));
  }
  const count = inboxOf(tree);
  if (reg.opts.inbox !== false && count > 0) parts.push(inboxRow(tree, count));
  reg.slot.hidden = !parts.length;
  fill(reg.slot, parts);
}

// The 미분류 row: what has no folder yet, with its own 정리하기.
export function inboxRow(tree, count = inboxOf(tree)) {
  const busyNow = !!store.data?.status?.[tree]?.running;
  return h("div", { class: "ao-line ao-inbox", "data-key": `ao-inbox-${tree}` }, icon("folder"),
    h("span", { class: "ao-text" }, "미분류", h("span", { class: "ao-count" }, num(count))),
    btn("정리하기", () => quickRun(tree), { kind: "small", attrs: { disabled: busyNow ? "true" : null, "aria-label": `미분류 ${num(count)}개 정리하기` } }));
}

function announce(tree, batch, moved, created) {
  const text = moved ? `방금 ${num(moved)}개를 정리했습니다` : `방금 폴더 ${num(created || 0)}개를 정리했습니다`;
  recent.set(tree, { batch, text: `${text} · 되돌리기 가능`, until: Date.now() + UNDO_MS });
  setTimeout(paintAll, UNDO_MS + 200);
  // The toast holds its button for 30 s (and while the pointer or the keyboard is on it); the sidebar line stays as long, as the
  // keyboard way to the same button.
  toast(`${text} · 되돌리기`, { ms: UNDO_MS, action: { label: "되돌리기", onclick: () => undo(tree, batch) } });
}

// --- running --------------------------------------------------------------------------------------

async function start(tree, body) {
  try {
    await call(`/${tree}/run`, "POST", body);
  } catch (error) {
    if (error.code === "busy") { toast("이미 정리하고 있습니다. 끝나면 다시 시도하세요."); return false; }
    throw error;
  }
  look();
  return true;
}

// 미분류의 정리하기: no questions, the 정리 menu has the other scopes.
async function quickRun(tree) {
  try { await start(tree, { scope: "unfiled" }); } catch (error) { say(error); }
}

async function cancel(tree) {
  try { await call(`/${tree}/cancel`, "POST", {}); toast("정리를 멈추고 있습니다."); look(); } catch (error) { say(error); }
}

const radioRow = (name, value, label, { checked = false, disabled = false, help } = {}) =>
  h("label", { class: "check ao-opt" }, h("input", { type: "radio", name, value, checked, disabled }),
    h("span", null, label, help && h("span", { class: "help ao-help" }, help)));

// 지금 정리: the scope, and in one sentence what happens next.
export function openRun(tree, preset = {}) {
  if (!regs.has(tree)) return;
  const data = store.data;
  const sel = regs.get(tree).opts.selected?.() || [];
  const unfiled = inboxOf(tree);
  const setting = data?.trees?.[tree];
  const start0 = preset.bootstrap ? "bootstrap" : preset.scope || (sel.length ? "selected" : unfiled ? "unfiled" : "all");
  const scopes = preset.scope === "folder"
    ? [["folder", `이 폴더: ${preset.name || ""}`, "폴더 안의 항목이 더 알맞은 곳이 있는지 다시 봅니다."]]
    : [["selected", `선택한 항목 (${num(sel.length)}개)`, sel.length ? null : "트리에서 항목을 먼저 고르세요.", sel.length === 0],
      ["unfiled", `정리 안 된 항목 (${num(unfiled)}개)`, unfiled ? null : "정리할 미분류 항목이 없습니다.", unfiled === 0],
      ["all", "전체 다시 정리", "모든 항목을 다시 봅니다. 시간이 더 걸립니다."],
      ["bootstrap", "AI가 폴더 구조부터 만들기", "폴더가 없거나 대부분 미분류일 때 알맞은 폴더 구조를 먼저 제안합니다."]];
  const rows = scopes.map(([value, label, help, disabled]) => radioRow("ao-scope", value, label, { checked: value === start0 && !disabled, disabled: !!disabled, help }));
  const structure = h("input", { type: "checkbox", name: "ao-structure", checked: setting?.structure !== false });
  const effect = mode(tree) === "auto"
    ? "정리가 끝나면 바로 옮깁니다. 끝난 뒤 30초 동안, 그리고 정리 기록에서 언제든 되돌릴 수 있습니다."
    : "AI가 어디로 옮길지 제안만 만듭니다. 확인하기 전에는 아무것도 옮기지 않습니다.";
  const send = data?.rules_only_effective
    ? "AI 없이 규칙만 씁니다. 내용은 AI 연결로 보내지 않습니다."
    : data?.disclosure || "정리를 위해 제목과 짧은 발췌(최대 200자)가 AI 연결로 전송됩니다.";
  const levels = data?.ai?.app_efforts;
  const effort = levels?.length && !data.rules_only_effective ? h("select", { "data-key": "ao-effort" },
    h("option", { value: "" }, data.ai.effort ? `연결 기본값 · ${effortLabel(data.ai.effort)}` : "연결 기본값"),
    levels.map((level) => h("option", { value: level }, effortLabel(level)))) : null;
  const submit = h("button", { type: "submit", class: "btn primary" }, "정리 시작");
  const dialog = openDialog({
    title: `${NAMES[tree]} 정리`,
    body: h("div", { class: "stack ao-run-body" },
      h("fieldset", { class: "ao-scopes" }, h("legend", { class: "ao-legend" }, "정리할 범위"), rows),
      h("label", { class: "check ao-opt" }, structure, h("span", null, "폴더 구조도 정리 ",
        h("span", { class: "help ao-help" }, "폴더 이름 바꾸기, 합치기, 나누기까지 함께 제안합니다."))),
      effort && h("label", { class: "field" }, h("span", { class: "label" }, "Claude Code 추론 강도 · 이번 정리만"), effort),
      h("p", null, effect), h("p", { class: "help" }, send), h("p", { class: "help" }, PROMISE)),
    footer: [btn("취소", () => dialog.close()), submit],
    onSubmit: () => {
      const scope = dialog.form.elements["ao-scope"]?.value;
      if (!scope) return;
      const body = scope === "bootstrap" ? { scope: "all", bootstrap: true }
        : scope === "folder" ? { scope, folder: preset.folder }
          : scope === "selected" ? { scope, ids: sel } : { scope };
      body.structure = structure.checked;
      if (effort?.value) body.effort = effort.value;
      busy(submit, () => start(tree, body)).then((ok) => { if (ok) dialog.close(); }, dialog.setError);
    },
  });
}

// --- the menu -------------------------------------------------------------------------------------

// 폴더 구조 다시 짜기: the multi-level preview of orgtree.js; its apply ends in the same toast with 되돌리기.
const openStructureOf = (tree) => openStructure(tree, { call, applied: (done) => applied(tree, done), names: NAMES });

export function menu(tree, anchor) {
  const reg = regs.get(tree);
  if (!reg) return;
  look();
  const data = store.data;
  const info = data?.trees?.[tree];
  const pending = data?.pending?.[tree];
  const flat = inboxOf(tree) > 0 && (reg.opts.empty?.() || Object.keys(marks.get(tree)?.folders || {}).length === 0);
  const items = [
    { label: "지금 정리…", icon: "spark", sub: "범위를 고르고 시작합니다", onSelect: () => openRun(tree) },
    flat ? { label: "AI가 폴더 구조부터 만들기…", icon: "folder-plus", onSelect: () => openStructureOf(tree) }
      : { label: "폴더 구조 다시 짜기…", icon: "folder-plus", sub: "여러 단계 폴더로 다시 나눕니다", onSelect: () => openStructureOf(tree) },
    pending && { label: `정리 제안 ${num(pending.count)}개 검토`, icon: "list-check", onSelect: () => openReview(tree) },
    "sep",
    ...MODES.map(([value, label]) => ({ label: `모드: ${label}`, radio: true, checked: (info?.mode || "suggest") === value,
      onSelect: () => patch({ trees: { [tree]: { mode: value } } }, `${NAMES[tree]} 정리 모드를 ${label}(으)로 바꿨습니다.`) })),
    "sep",
    { label: "정리 기록", icon: "history", onSelect: () => openLog(tree) },
    { label: "정리 설정…", icon: "gear", onSelect: () => (app.openOrganizeSettings ? app.openOrganizeSettings() : app.go("settings")) },
    ...(reg.opts.more?.() || []),
    reg.opts.legacy && "sep",
    reg.opts.legacy && { label: reg.opts.legacy.label, icon: "spark", onSelect: reg.opts.legacy.run },
  ];
  openMenu(anchor, items);
}

async function patch(body, done) {
  try {
    const data = await app.api(path("/settings"), "PATCH", body);
    ingest(data);
    if (done) toast(done);
    return data;
  } catch (error) { say(error); throw error; }
}

// Items for the right-click menu of a folder: `name` for the sheet that asks the scope.
export function folderItems(tree, id, name = "") {
  const f = marks.get(tree)?.folders?.[id] || {};
  const owned = f.owner === "ai";
  return [
    "sep",
    { label: "이 폴더 다시 정리", icon: "spark", onSelect: () => openRun(tree, { scope: "folder", folder: id, name }) },
    { label: "정리 제외", icon: "x", check: true, checked: !!f.excluded, sub: "자동 정리가 이 폴더를 건드리지 않습니다",
      onSelect: () => setFolder(tree, id, { excluded: !f.excluded }) },
    owned
      ? { label: "직접 관리로 바꾸기", icon: "edit", sub: "AI가 이 폴더의 이름과 자리를 바꾸지 않습니다", onSelect: () => setFolder(tree, id, { managed: false }) }
      : { label: "AI가 관리하도록 맡기기", icon: "spark", sub: "AI가 이름과 구조를 다듬을 수 있습니다", onSelect: () => setFolder(tree, id, { managed: true }) },
  ];
}

// Items for one or more items: 자리 고정 (never moved by itself).
export function itemItems(tree, ids) {
  const list = [].concat(ids);
  const all = list.length > 0 && list.every((id) => marks.get(tree)?.items?.[id]?.locked);
  return [{ label: all ? "자리 고정 해제" : "자리 고정", icon: "lock", sub: all ? null : "자동 정리가 옮기지 않습니다",
    onSelect: () => lock(tree, list, !all) }];
}

async function setFolder(tree, id, body) {
  try {
    await call(`/${tree}/folder`, "POST", { id, ...body });
    await loadMarks(tree);
    toast(body.excluded === true ? "이 폴더를 정리에서 제외했습니다." : body.excluded === false ? "이 폴더를 다시 정리에 넣었습니다."
      : body.managed ? "AI가 이 폴더를 관리합니다." : "이 폴더를 직접 관리합니다.");
  } catch (error) { say(error); }
}

async function lock(tree, ids, locked) {
  try {
    await call(`/${tree}/lock`, "POST", { ids, locked });
    await loadMarks(tree);
    toast(locked ? `${num(ids.length)}개의 자리를 고정했습니다. 자동 정리가 옮기지 않습니다.` : "자리 고정을 풀었습니다.");
  } catch (error) { say(error); }
}

// --- marks: badge, lock, why ----------------------------------------------------------------------

// Why the AI filed an item where it is ("Git 저장소 · .git 폴더 + 원격 주소"), or "" when it did not.
export const whyOf = (tree, id) => marks.get(tree)?.items?.[id]?.ai?.reason || "";
// The rules the person made ('이 자료는 항상 …로'): [{ by, value, folder, label }].
export const pinsOf = (tree) => marks.get(tree)?.pins || [];

// 항상 이 분류로: a rule by host, kind or folder that the next organising applies first.
export function pinDialog(tree, id, { label, folder, folderName, options }) {
  const rows = options.map(([value, text], n) => h("label", { class: "check ao-opt" },
    h("input", { type: "radio", name: "ao-pin", value, checked: n === 0 }), h("span", null, text)));
  const kept = pinsOf(tree).filter((p) => p.folder === folder);
  const submit = h("button", { type: "submit", class: "btn primary" }, "규칙 만들기");
  const dialog = openDialog({
    title: `항상 ‘${folderName}’로`,
    body: h("div", { class: "stack" },
      h("p", null, `‘${label}’과(와) 같은 자료는 다음 정리부터 ‘${folderName}’에 넣습니다. 지금 있는 자료는 옮기지 않습니다.`),
      h("fieldset", { class: "ao-scopes" }, h("legend", { class: "ao-legend" }, "무엇이 같으면"), rows),
      kept.length > 0 && h("div", { class: "stack" }, h("p", { class: "help" }, "이 분류의 규칙"),
        h("ul", { class: "ao-items" }, kept.map((p) => h("li", { class: "ao-item row" },
          h("span", { class: "grow" }, `${{ host: "호스트", class: "종류", path: "폴더" }[p.by] || p.by} ${p.label || p.value}`),
          btn("지우기", async (e) => {
            try { await busy(e.currentTarget, () => call(`/${tree}/pin`, "POST", { by: p.by, value: p.value, remove: true })); await loadMarks(tree); dialog.close(); toast("규칙을 지웠습니다."); } catch (error) { dialog.setError(error); }
          }, { kind: "small quiet" })))))),
    footer: [btn("취소", () => dialog.close()), submit],
    onSubmit: () => busy(submit, async () => {
      const by = dialog.form.elements["ao-pin"]?.value;
      if (!by) return;
      try {
        const { rule } = await call(`/${tree}/pin`, "POST", { id, by, folder });
        await loadMarks(tree);
        dialog.close();
        toast(`규칙을 만들었습니다: ${rule.label || rule.value} → ‘${folderName}’`);
      } catch (error) { dialog.setError(error); }
    }),
  });
}

export async function loadMarks(tree) {
  if (!app?.state?.id) return;
  const base = app.base();
  try {
    const data = await app.api(`${base}/autoorg/${tree}/marks`);
    if (base !== app.base()) return;
    marks.set(tree, data);
  } catch (error) { return; }
  for (const d of decos.get(tree) || []) paintMarks(tree, d);
  paintSlot(tree);
  regs.get(tree)?.opts.onMarks?.();
}

// Adds the marks to the rows of a tree. `resolve(root)` -> [{ row, kind: "folder"|"item"|"inbox", id, at? }] (at: the
// element the mark goes before). It repaints by itself when the tree does.
export function decorate(tree, root, resolve) {
  const entry = { root, resolve, queued: false };
  decos.set(tree, [...(decos.get(tree) || []), entry]);
  new MutationObserver(() => {
    if (entry.queued) return;
    entry.queued = true;
    requestAnimationFrame(() => { entry.queued = false; paintMarks(tree, entry); });
  }).observe(root, { childList: true, subtree: true });
  paintMarks(tree, entry);
}

const glyph = (cls, name, title) => h("span", { class: `ao-glyph ${cls}`, title }, icon(name));

function paintMarks(tree, { root, resolve }) {
  const data = marks.get(tree);
  if (!data) return;
  for (const { row, kind, id, at } of resolve(root)) {
    const parts = [];
    if (kind === "folder") {
      const f = data.folders?.[id];
      if (f?.owner === "ai") parts.push(["ai", glyph("ao-badge", "spark", AI_BADGE)]);
      if (f?.excluded) parts.push(["ex", h("span", { class: "ao-glyph ao-ex", title: "정리 제외 · 자동 정리가 이 폴더를 건드리지 않습니다" }, "제외")]);
    } else if (kind === "item") {
      const i = data.items?.[id];
      if (i?.locked) parts.push(["lock", glyph("ao-lock", "lock", "자리 고정 · 자동 정리가 옮기지 않습니다")]);
      if (i?.ai?.reason) parts.push([`why:${i.ai.reason}`, glyph("ao-why", "spark", `여기로 온 이유: ${i.ai.reason}`)]);
    } else if (kind === "inbox" && (data.inbox ?? 0) > 0) {
      parts.push([`inbox:${data.inbox}`, btn("정리하기", (e) => { e.stopPropagation(); quickRun(tree); },
        { kind: "quiet small ao-inline", attrs: { tabindex: "-1", "aria-label": "미분류 항목 정리하기", "data-key": `ao-inbox-${tree}` } })]);
    }
    const sig = parts.map(([key]) => key).join("|");
    const old = [...row.children].find((c) => c.classList?.contains("ao-deco"));
    if (old && old.getAttribute("data-sig") === sig) continue;
    old?.remove();
    if (!sig) continue;
    const mark = h("span", { class: "ao-deco", "data-sig": sig, "aria-hidden": kind === "inbox" ? null : "true" }, parts.map(([, node]) => node));
    if (at && at.parentNode === row) row.insertBefore(mark, at); else row.append(mark);
  }
}

// --- the review sheet -----------------------------------------------------------------------------

const KINDS = { create_folder: "폴더 만들기", rename_folder: "이름 바꾸기", merge_folders: "폴더 합치기", split_folder: "폴더 나누기",
  move_folder: "폴더 옮기기", delete_empty_folder: "빈 폴더 지우기" };

function folderDiff(preview) {
  const before = preview?.before || [], after = preview?.after || [];
  if (!before.length && !after.length) return null;
  const was = new Set(before), will = new Set(after);
  if (before.length === after.length && before.every((p) => will.has(p))) return null;
  const column = (title, paths, mark, other, word) => h("div", { class: "ao-col" }, h("h4", null, title),
    paths.length ? h("ul", { class: "ao-paths" }, paths.slice().sort((a, b) => a.localeCompare(b, "ko")).map((p) => {
      const parts = p.split("/");
      return h("li", { class: `ao-path ao-d${Math.min(parts.length, 6)}${other.has(p) ? "" : ` ${mark}`}` },
        icon("folder", "ao-pico"), h("span", null, parts[parts.length - 1]), !other.has(p) && h("span", { class: "chip ao-chip-mark" }, word));
    })) : h("p", { class: "help" }, "폴더 없음"));
  return h("details", { class: "ao-diff", open: true }, h("summary", null, "폴더 구조 바뀌는 모습"),
    h("div", { class: "ao-cols" }, column("지금", before, "ao-del", will, "사라짐"), column("정리 후", after, "ao-add", was, "새 폴더")));
}

export async function openReview(tree) {
  if (reviewing || !app) return;
  let proposal;
  try { proposal = await call(`/${tree}/proposal`); } catch (error) {
    if (error.code === "none" || error.status === 404) { toast("검토할 정리 제안이 없습니다."); paintAll(); return; }
    say(error); return;
  }
  reviewing = true;
  const ticked = new Set();       // op ids that stay ticked
  const inputs = new Map();       // op id -> checkbox
  const groupBoxes = [];
  const box = (op, label) => {
    ticked.add(op);
    const input = h("input", { type: "checkbox", checked: true, "aria-label": label,
      onchange: () => { if (input.checked) ticked.add(op); else ticked.delete(op); sync(); } });
    inputs.set(op, input);
    return input;
  };
  const groups = proposal.groups || [], structure = proposal.structure || [], titles = proposal.titles || [];
  const all = new Set([...groups.flatMap((g) => g.items.map((i) => i.op)), ...structure.map((s) => s.op), ...titles.map((t) => t.op)]);

  const groupEls = groups.map((g) => {
    const name = g.target.path || g.target.name || "미분류";
    const master = h("input", { type: "checkbox", checked: true, "aria-label": `${name} 전체 선택`,
      onchange: () => { for (const i of g.items) { const c = inputs.get(i.op); c.checked = master.checked; master.checked ? ticked.add(i.op) : ticked.delete(i.op); } sync(); } });
    groupBoxes.push({ master, ops: g.items.map((i) => i.op) });
    return h("section", { class: "ao-group" },
      h("div", { class: "ao-ghead" }, master, icon(g.target.new ? "folder-plus" : "folder"), h("h3", null, name),
        g.target.new && h("span", { class: "chip accent" }, "새 폴더"), h("span", { class: "help" }, `${num(g.items.length)}개`)),
      h("ul", { class: "ao-items" }, g.items.map((i) => h("li", { class: "ao-item" },
        h("label", { class: "check" }, box(i.op, `${i.title} 옮기기`),
          h("span", { class: "ao-itext" }, h("span", { class: "ao-ititle" }, i.title),
            h("span", { class: "help" }, `${i.from || "미분류"} → ${name}${i.reason ? ` · ${i.reason}` : ""}`)))))));
  });
  const structureEl = structure.length > 0 && h("section", { class: "ao-group" }, h("h3", null, "구조 정리"),
    h("ul", { class: "ao-items" }, structure.map((s) => h("li", { class: "ao-item" },
      h("label", { class: "check" }, box(s.op, s.text),
        h("span", { class: "ao-itext" }, h("span", { class: "ao-ititle" }, s.text),
          h("span", { class: "help" }, `${KINDS[s.kind] || s.kind}${s.reason ? ` · ${s.reason}` : ""}`)))))),
    folderDiff(proposal.preview));
  const titlesEl = titles.length > 0 && h("section", { class: "ao-group" }, h("h3", null, "제목"),
    h("ul", { class: "ao-items" }, titles.map((t) => h("li", { class: "ao-item" },
      h("label", { class: "check" }, box(t.op, `${t.before} 제목 바꾸기`),
        h("span", { class: "ao-itext" }, h("span", { class: "ao-ititle" }, `${t.before} → ${t.after}`),
          t.reason && h("span", { class: "help" }, t.reason)))))));

  const summary = h("p", { class: "ao-sum", role: "status", "aria-live": "polite" });
  const applyAll = h("button", { type: "submit", class: "btn primary" }, "전부 적용");
  const applySome = btn("선택 적용", () => run(false), { kind: "" });
  const dismiss = btn("이 제안 무시", () => ignore(), { kind: "quiet" });
  const newFolders = () => {
    const made = new Set();
    for (const g of groups) if (g.target.new && g.items.some((i) => ticked.has(i.op))) made.add(g.target.path || g.target.name);
    for (const s of structure) if (s.kind === "create_folder" && ticked.has(s.op)) made.add(s.path || s.after || s.text);
    return made.size;
  };
  function sync() {
    const moves = groups.reduce((n, g) => n + g.items.filter((i) => ticked.has(i.op)).length, 0);
    const s = structure.filter((x) => ticked.has(x.op)).length, t = titles.filter((x) => ticked.has(x.op)).length;
    const more = [s && `구조 정리 ${num(s)}건`, t && `제목 ${num(t)}개 바꾸기`].filter(Boolean);
    summary.textContent = `${num(moves)}개를 옮기고 폴더 ${num(newFolders())}개를 만듭니다.${more.length ? ` (${more.join(", ")} 포함)` : ""} 나중에 되돌릴 수 있습니다.`;
    for (const g of groupBoxes) {
      const n = g.ops.filter((op) => ticked.has(op)).length;
      g.master.checked = n === g.ops.length;
      g.master.indeterminate = n > 0 && n < g.ops.length;
    }
    const every = ticked.size === all.size;
    applySome.disabled = ticked.size === 0 || every;
    applyAll.disabled = all.size === 0;
    applyAll.className = `btn ${every ? "primary" : ""}`.trim();
    applySome.className = `btn ${!every && ticked.size ? "primary" : ""}`.trim();
  }
  const guard = proposal.guard?.kind === "one_folder" && callout("warn",
    h("p", null, `종류가 다른 항목의 ${num(proposal.guard.share)}%가 ‘${proposal.guard.folder}’ 한 곳으로 가려고 해서 `
      + `${num(proposal.guard.held)}건은 옮기지 않았습니다. 종류가 분명한 항목만 아래에 남겼습니다.`), {
      head: "AI가 한 분류로만 묶었습니다",
      action: h("span", { class: "row" },
        btn("다시 시도", () => { dialog.close(); openRun(tree); }, { kind: "small", attrs: { "data-key": `ao-guard-retry-${tree}` } }),
        btn("직접 고르기", () => ignore(true), { kind: "small quiet", attrs: { "data-key": `ao-guard-hand-${tree}` } })) });
  const dialog = openDialog({
    title: `${NAMES[tree]} 정리 제안 · ${num(proposal.count ?? all.size)}개`, wide: true, cls: "ao-review",
    body: h("div", { class: "stack" },
      guard,
      h("p", { class: "help" }, `${proposal.model ? `${proposal.model}이(가) 만든 제안입니다.` : "규칙만으로 만든 제안입니다."} 옮기기 전에는 아무것도 바뀌지 않습니다.`),
      ...groupEls, structureEl, titlesEl,
      (proposal.notes || []).length > 0 && callout("info", h("ul", { class: "ao-notes" }, proposal.notes.map((n) => h("li", null, n)))),
      summary),
    footer: [dismiss, applySome, applyAll],
    onSubmit: () => run(true),
    onClose: () => { reviewing = false; },
  });
  sync();

  async function run(everything) {
    const button = everything ? applyAll : applySome;
    try {
      const done = await busy(button, () => call(`/${tree}/proposal/apply`, "POST", { id: proposal.id, ops: everything ? null : [...ticked] }));
      if (!done) return;
      dialog.close();
      applied(tree, done);
    } catch (error) { dialog.setError(error); }
  }
  async function ignore(byHand = false) {
    try {
      await busy(dismiss, () => call(`/${tree}/proposal/dismiss`, "POST", { id: proposal.id }));
      dialog.close();
      toast(byHand ? "제안을 접었습니다. 항목의 메뉴에서 분류를 직접 고르세요." : "이 제안을 무시했습니다.");
      look();
    } catch (error) { dialog.setError(error); }
  }
}

// What an applied batch says: the toast with 되돌리기, and the tree read again.
function applied(tree, done) {
  seen.set(tree, done.batch);
  const n = (done.moved || 0) + (done.titled || 0);
  if (n || done.created || done.structure) announce(tree, done.batch, n, done.created);
  else toast("옮긴 항목이 없습니다.");
  const trouble = (done.failed?.length || 0) + (done.skipped?.length || 0);
  if (trouble) toast(`${num(trouble)}개는 옮기지 않았습니다. 정리 기록에서 이유를 볼 수 있습니다.`, { ms: 8000 });
  refreshTree(tree);
  loadMarks(tree);
  look();
}

async function undo(tree, batch) {
  try {
    const done = await call(`/${tree}/undo`, "POST", { batch });
    recent.delete(tree);
    toast(`${num(done.restored || 0)}개를 원래 자리로 되돌렸습니다.${done.skipped?.length ? ` ${num(done.skipped.length)}개는 그 뒤에 직접 옮겨서 그대로 두었습니다.` : ""}`, { ms: 8000 });
    refreshTree(tree);
    loadMarks(tree);
    look();
    return true;
  } catch (error) { say(error); return false; }
}

// --- the log --------------------------------------------------------------------------------------

export async function openLog(tree) {
  const list = h("div", { class: "stack ao-log" }, skeleton());
  const dialog = openDialog({ title: `${NAMES[tree]} 정리 기록`, wide: true, cls: "ao-logdlg", body: list, footer: btn("닫기", () => dialog.close()) });
  async function paint() {
    try {
      const { batches } = await call(`/${tree}/log`);
      fill(list, batches.length ? h("ul", { class: "ao-batches" }, batches.map(batchRow))
        : h("p", { class: "help" }, "아직 정리 기록이 없습니다."));
    } catch (error) { fill(list, callout("crit", h("p", null, error.message || String(error)))); }
  }
  function batchRow(b) {
    const detail = h("div", { class: "ao-detail" });
    let loaded = false;
    const facts = [`${TRIGGERS[b.trigger] || b.trigger}`, b.mode === "auto" ? "자동" : "제안만", `옮김 ${num(b.moved || 0)}`,
      `새 폴더 ${num(b.created || 0)}`, b.structure ? `구조 ${num(b.structure)}` : null, b.titled ? `제목 ${num(b.titled)}` : null,
      b.model || "규칙만", b.failed ? `실패 ${num(b.failed)}` : null].filter(Boolean);
    const undoButton = btn(b.undone ? "되돌림" : "이 정리 되돌리기", async () => {
      const yes = await confirmDialog({ title: "이 정리를 되돌릴까요?",
        text: `${when(b.at)}에 한 정리로 옮긴 항목을 원래 자리로 돌리고, 그때 만든 빈 폴더를 지웁니다. 그 뒤에 직접 옮긴 항목은 그대로 둡니다.`, ok: "되돌리기" });
      if (!yes) return;
      if (await undo(tree, b.id)) paint();
    }, { kind: "small", attrs: { disabled: b.undone ? "true" : null, "data-key": `ao-log-undo-${b.id}` } });
    return h("li", { class: "ao-batch" },
      h("div", { class: "ao-bhead" }, h("span", { class: "ao-when" }, when(b.at)), h("span", { class: "ao-facts" }, facts.join(" · ")), undoButton),
      h("details", { class: "ao-more", ontoggle: async (e) => {
        if (!e.currentTarget.open || loaded) return;
        loaded = true;
        try {
          const full = await call(`/${tree}/log/${b.id}`);
          fill(detail, (full.ops || []).length ? h("ul", { class: "ao-ops" }, full.ops.map((op) => h("li", { class: `ao-op ao-${op.state}` },
            h("span", null, op.text), op.reason && h("span", { class: "help" }, ` · ${op.reason}`),
            h("span", { class: "chip" }, OP_STATE[op.state] || op.state)))) : h("p", { class: "help" }, "자세한 기록이 없습니다."));
        } catch (error) { loaded = false; fill(detail, h("p", { class: "help" }, error.message || String(error))); }
      } }, h("summary", null, "자세히"), detail));
  }
  paint();
}

// --- 설정 › 정리 -----------------------------------------------------------------------------------

export function settingsCard(given, card) {
  app = given;
  let failed = null;

  async function save(body) {
    try { ingest(await app.api(path("/settings"), "PATCH", body)); } catch (error) { toast(error.message || String(error), { ms: 8000 }); throw error; }
  }

  function treeRow(tree, info) {
    const off = info.available === false;
    const name = `${tree}-mode`;
    const group = h("div", { class: "seg ao-seg", role: "radiogroup", "aria-label": `${info.label || NAMES[tree]} 정리 모드` },
      MODES.map(([value, label]) => h("label", null,
        h("input", { type: "radio", name, value, checked: info.mode === value, disabled: off,
          onchange: () => save({ trees: { [tree]: { mode: value } } }).catch(paint) }),
        h("span", null, label))));
    return h("div", { class: "set-row ao-trow", "data-tree": tree },
      h("div", { class: "set-label" }, h("span", { class: "label" }, info.label || NAMES[tree]),
        h("p", { class: "help" }, MODES.find(([v]) => v === info.mode)?.[2] || "")),
      h("div", { class: "ao-ctl" }, group,
        switchControl({ label: "자동 구조 관리", checked: info.structure !== false, disabled: off,
          onchange: (next) => save({ trees: { [tree]: { structure: next } } }) }),
        switchControl({ label: "제목도 정리", checked: !!info.titles, disabled: off,
          onchange: (next) => save({ trees: { [tree]: { titles: next } } }) })));
  }

  function paint() {
    const data = store.data;
    if (!app.state.id) { fill(card, h("p", { class: "help" }, "프로젝트를 열면 정리 설정이 보입니다.")); return; }
    if (failed) { fill(card, callout("crit", h("p", null, failed.message || String(failed))), btn("다시 시도", loadCard)); return; }
    if (!data) { fill(card, skeleton()); return; }
    const minInput = h("input", { type: "number", class: "ao-num", min: "5", max: "500", step: "1", value: String(data.min_unfiled ?? 10),
      "aria-label": "정리 안 된 항목이 이만큼 이상일 때 하루 한 번 정리", "data-key": "ao-min",
      onchange: () => {
        const n = Math.min(500, Math.max(5, Math.round(Number(minInput.value) || 10)));
        minInput.value = String(n);
        save({ min_unfiled: n }).catch(paint);
      } });
    const ready = data.ai?.ready !== false;
    fill(card,
      h("p", { class: "help" }, "새 대화, 노트, 자료가 쌓이면 알맞은 폴더로 옮기거나 새 폴더를 제안합니다. 트리마다 따로 정합니다."),
      // a tree without a folder backend (대시보드 until it has folders) is not offered
      Object.entries(data.trees || {}).filter(([, info]) => info.available !== false).map(([tree, info]) => treeRow(tree, info)),
      h("div", { class: "set-row" },
        h("div", { class: "set-label" }, h("span", { class: "label" }, "정리 안 된 항목이 쌓이면"),
          h("p", { class: "help" }, "미분류가 이 개수 이상이면 하루 한 번 정리합니다. (5~500)")),
        h("label", { class: "ao-minline" }, minInput, h("span", null, "개 이상일 때"))),
      h("div", { class: "set-row" },
        h("div", { class: "set-label" }, h("span", { class: "label" }, "규칙만 쓰기 (AI 없이)"),
          h("p", { class: "help" }, ready ? (data.rules_only_effective ? "지금 규칙만 씁니다. 내용은 AI 연결로 보내지 않습니다."
            : "지금 규칙으로 먼저 고르고, 애매한 것만 AI에게 묻습니다.")
            : `AI 연결이 준비되지 않아 규칙만 씁니다.${data.ai?.reason ? ` (${data.ai.reason})` : ""}`)),
        switchControl({ label: "규칙만 쓰기", checked: !!data.rules_only_effective, disabled: !ready, key: "ao-rules",
          onchange: (next) => save({ rules_only: next }) })),
      callout("info", [h("p", null, data.disclosure || "정리를 위해 제목과 짧은 발췌(최대 200자)가 AI 연결로 전송됩니다."),
        h("p", null, PROMISE)]));
  }

  async function loadCard() {
    if (!app.state.id) { paint(); return; }
    try { failed = null; await load(); paint(); } catch (error) { failed = error; paint(); }
  }
  card.addEventListener("ao-data", () => { if (!card.contains(document.activeElement) || document.activeElement === card) paint(); });
  cardLive = card;
  return { load: async () => { cardLive = card; await loadCard(); arm(); } };
}
