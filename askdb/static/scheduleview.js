// A schedule block drawn (design boards 3): ```kanban and ```timeline fences as 보드, 타임라인 or 표, edited in place.
// The text of the note is the truth: every change here is `opts.edit(line, make)`, which the wiki runs as one change of the
// editor's history (wiki.js scheduleChange). Card text reaches the page only as text nodes through h(); positions only as
// --sc-* custom properties. `today` is given (todayLocal() is read at the hook sites only), the clock is not read here.
import { h, btn, icon, openMenu, openDialog, toast, codeBlock } from "./ui.js";
import { strip as unmarked } from "./keywords.js";
import * as S from "./schedule.js";
import { timelineNode } from "./scheduletimeline.js";
import { cardDialog } from "./schedulecard.js";

export { S as schedule };

const pad = (n) => String(n).padStart(2, "0");
// The local calendar date. The one clock read of the schedule blocks, called at the hook sites only.
export const todayLocal = (now = new Date()) => `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;

const VIEW_NAMES = [["board", "보드"], ["timeline", "타임라인"], ["table", "표"]];
const UNIT_NAMES = [["day", "일"], ["week", "주"], ["month", "월"], ["quarter", "분기"]];
const WORDS = { board: "보드", timeline: "타임라인", table: "표" };
const PRIORITY_WORD = { high: "높음", mid: "보통", low: "낮음" };
const norm = (text) => String(text).replace(/\r/g, "");

// ---- words -----------------------------------------------------------------------------------------------------------

// 을/를 and 은/는 after a word, by its last syllable.
const hasFinal = (word) => { const c = String(word).trim().slice(-1).charCodeAt(0); return c >= 0xac00 && c <= 0xd7a3 && (c - 0xac00) % 28 !== 0; };
export const eul = (word) => `${word}${hasFinal(word) ? "을" : "를"}`;
export const cut = (text, n = 200) => { const t = String(text); return t.length > n ? `${t.slice(0, n)}…` : t; };

// 3월 20일, with the year when it is not today's year (or today is not known).
export function dayLabel(text, today) {
  const n = S.dayNumber(text);
  if (n === null) return String(text);
  const [y, m, d] = S.ymd(n), here = today ? S.dayNumber(today) : null;
  return here !== null && S.ymd(here)[0] === y ? `${m}월 ${d}일` : `${y}년 ${m}월 ${d}일`;
}
export function rangeLabel(start, end, today) {
  const a = S.dayNumber(start), b = S.dayNumber(end);
  const days = a === null || b === null ? 1 : b - a + 1;
  return start === end ? `${dayLabel(end, today)} (1일)` : `${dayLabel(start, today)} ~ ${dayLabel(end, today)} (${days}일)`;
}

// ---- what a view remembers across a redraw (the note is drawn again after every change) ---------------------------------

const memory = new Map();
const KEEP = 200;
function stateFor(key) {
  let st = memory.get(key);
  if (!st) { st = { view: null, zoom: null, collapsed: new Set(), left: null, top: 0, told: false }; memory.set(key, st); }
  else { memory.delete(key); memory.set(key, st); }
  if (memory.size > KEEP) memory.delete(memory.keys().next().value);
  return st;
}

// What the next view built should do: say it, and put the focus back (set by a write, used once).
let pending = null;
const takePending = (key) => { if (!pending || pending.key !== key) return null; const p = pending; pending = null; return p; };
let justDragged = false;
export const dragged = () => justDragged;

// ---- the pointer: one way to drag for cards and bars -------------------------------------------------------------------

// Starts following the pointer of `e` on `el`: a mouse after `threshold` px, a finger after a 350 ms hold. begin() when it
// starts, move(dx, dy, event), finish(dx, dy, event), cancel() (Esc, or the pointer was taken away).
export function follow(el, e, { threshold = 6, early = false, begin, move, finish, cancel }) {
  if (e.pointerType === "mouse" && e.button !== 0) return;
  const sx = e.clientX, sy = e.clientY, touch = e.pointerType !== "mouse";
  let active = false, timer = null;
  const stop = () => {
    clearTimeout(timer);
    el.removeEventListener("pointermove", onmove);
    el.removeEventListener("pointerup", onup);
    el.removeEventListener("pointercancel", oncancel);
    document.removeEventListener("keydown", onkey, true);
    document.removeEventListener("touchmove", onscroll);
    try { el.releasePointerCapture(e.pointerId); } catch (error) { /* not captured */ }
  };
  const start = () => {
    active = true;
    try { el.setPointerCapture(e.pointerId); } catch (error) { /* gone */ }
    begin?.();
  };
  const onscroll = (ev) => { if (active && ev.cancelable) ev.preventDefault(); };
  const onmove = (ev) => {
    const dx = ev.clientX - sx, dy = ev.clientY - sy;
    if (!active) {
      if (touch) { if (Math.hypot(dx, dy) > 8) stop(); return; }   // the finger is scrolling
      if (Math.hypot(dx, dy) < threshold) return;
      start();
    }
    move?.(dx, dy, ev);
  };
  const onup = (ev) => {
    const was = active;
    stop();
    if (!was) return;
    justDragged = true;
    setTimeout(() => { justDragged = false; }, 0);
    finish?.(ev.clientX - sx, ev.clientY - sy, ev);
  };
  const oncancel = () => { const was = active; stop(); if (was) cancel?.(); };
  const onkey = (ev) => {
    if (ev.key !== "Escape" || !active) return;
    ev.preventDefault();
    ev.stopPropagation();
    stop();
    justDragged = true;
    setTimeout(() => { justDragged = false; }, 0);
    cancel?.();
  };
  // `early`: a mouse is followed from the press on (the pointer may leave a small bar before the first pixels are counted);
  // the click then comes to `el` itself, so only an element that is its own button asks for it
  if (early && !touch) { try { el.setPointerCapture(e.pointerId); } catch (error) { /* gone */ } }
  el.addEventListener("pointermove", onmove);
  el.addEventListener("pointerup", onup);
  el.addEventListener("pointercancel", oncancel);
  document.addEventListener("keydown", onkey, true);
  if (touch) {
    document.addEventListener("touchmove", onscroll, { passive: false });
    timer = setTimeout(start, 350);
  }
}

// ---- the grammar, as help --------------------------------------------------------------------------------------------

const HELP = `\`\`\`kanban   (칸반 보드)  또는  \`\`\`timeline   (타임라인)
  제목: 3월 출시 준비            (선택) 보기: 보드 | 타임라인 | 표   단위: 일 | 주 | 월 | 분기
  ## 할 일                       열(타임라인에서는 묶음). 다음 ## 까지의 카드가 듭니다
  - 로그인 화면 시안 @김민수 #디자인 2026-03-20 !높음 40% ^a1 <^b2 [[노트]]
      - [ ] 하위 확인              체크리스트
      메모: 한 줄 메모
  - ◆ 출시 2026-03-31            마일스톤
  - [x] 끝낸 카드                 체크 표시는 열과 따로입니다

  제목 뒤의 낱말: @담당  #라벨  날짜(2026-03-20 또는 2026-03-10~2026-03-14)
                  !높음 !보통 !낮음  40%  ^아이디  <^앞선 항목의 아이디  [[노트]]
  제목에 #3 처럼 보이는 낱말이 끝에 오면 \\#3 으로 씁니다.
  날짜는 YYYY-MM-DD 만 읽습니다. 읽지 못한 줄은 그대로 남습니다.
  "## 완료" 열(또는 "완료: 열 이름" 줄)에 든 카드는 끝난 것으로 봅니다.`;

function syntaxHelp() {
  const dialog = openDialog({ title: "지원하는 문법", body: [h("pre", { class: "wt-preview sc-help" }, HELP)], footer: [btn("닫기", () => dialog.close())] });
}

// One line of text asked for (a name for a column): resolves to the text, or null.
export function askName({ title, label, value = "", ok = "저장" }) {
  return new Promise((resolve) => {
    let answer = null;
    const input = h("input", { type: "text", class: "input", value, maxlength: "100", "aria-label": label, autocomplete: "off" });
    const dialog = openDialog({ title, body: [h("label", { class: "sc-field" }, h("span", null, label), input)],
      footer: [btn("취소", () => dialog.close()), h("button", { type: "submit", class: "btn primary" }, ok)],
      onSubmit: () => { const text = input.value.replace(/\s+/g, " ").trim(); if (!text) return; answer = text; dialog.close(); },
      onClose: () => resolve(answer) });
    input.select();
  });
}

// ---- the frame ---------------------------------------------------------------------------------------------------------

const keyOf = (code, lang, opts) => (opts.line ? `L${opts.line}:${lang}` : `C${lang}:${code.slice(0, 160)}`);

// scheduleNode(code, lang, opts) -> Node. opts: {today, mode: "edit"|"read", line, edit(line, make), open(target), undo(redo)}.
export function scheduleNode(code, lang, opts = {}) {
  const st = stateFor(keyOf(code, lang, opts));
  const host = h("div", { class: "sc-host" });
  const ctx = { code: norm(code), lang, opts: { mode: "read", ...opts }, st, host, today: opts.today || null };
  const draw = () => {
    let node;
    try { node = build(ctx, draw); } catch (error) {
      console.error(error);
      try { node = build(ctx, draw, "table"); } catch (again) {
        console.error(again);
        node = h("div", { class: "sc-view sc-failed" }, h("p", { class: "help", role: "note" }, "일정을 그리지 못했습니다."), codeBlock(code, { lang }));
      }
    }
    host.replaceChildren(node);
    settle(ctx, node);
  };
  draw();
  return host;
}

// After a draw: what a write asked for (a word said, the focus put back) and where the timeline was scrolled.
function settle(ctx, node) {
  const mine = ctx.pending;
  ctx.pending = null;
  const after = ctx.after || [];
  ctx.after = [];
  if (after.length) {
    let tries = 0;
    const run = () => { if (!node.isConnected && tries++ < 6) { requestAnimationFrame(run); return; } for (const fn of after) fn(); };
    requestAnimationFrame(run);
  }
  if (mine?.say) {
    const region = node.querySelector(".sr");
    setTimeout(() => { if (region) region.textContent = mine.say; }, 60);
  }
  if (mine?.focus) {
    let tries = 0;
    const put = () => {
      if (!node.isConnected && tries++ < 6) { requestAnimationFrame(put); return; }
      const target = node.querySelector(`[data-sc-focus="${CSS.escape(mine.focus)}"]`);
      if (target) { target.focus({ preventScroll: false }); target.scrollIntoView?.({ block: "nearest", inline: "nearest" }); }
    };
    requestAnimationFrame(put);
  }
}

function build(ctx, redraw, force = null) {
  const { lang, opts, st } = ctx;
  const model = S.parse(ctx.code, lang);
  ctx.model = model;
  ctx.edit = opts.mode === "edit" && !!opts.edit && !model.limit;
  ctx.redraw = redraw;
  ctx.write = (ops, hint) => write(ctx, ops, hint);
  ctx.say = (text) => { const region = ctx.host.querySelector(".sr"); if (region) { region.textContent = ""; setTimeout(() => { region.textContent = text; }, 30); } };
  ctx.openCard = (index, extra) => (opts.noCards ? undefined : cardDialog(ctx, index, extra));
  ctx.pending = takePending(keyOf(ctx.code, lang, opts)) || ctx.carry || null;
  ctx.carry = null;
  ctx.after = [];
  ctx.later = (fn) => ctx.after.push(fn);
  let view = force || st.view || model.meta.view || (lang === "timeline" ? "timeline" : "board");
  ctx.reason = null;
  if (model.limit) { view = "table"; ctx.reason = "항목이 많아 표로만 보여 줍니다."; }
  ctx.view = view;
  let body;
  if (view === "board") body = boardNode(ctx);
  else if (view === "timeline") {
    body = timelineNode(ctx);
    if (!body) { ctx.view = "table"; body = tableNode(ctx); }
  } else body = tableNode(ctx);
  const title = model.meta.title || "";
  return h("div", { class: "sc-view", "data-lang": lang, "data-view": ctx.view, role: "group", "aria-label": `일정: ${cut(title, 60) || WORDS[ctx.view]}` },
    frame(ctx, model, title),
    ctx.reason && ctx.view === "table" && h("p", { class: "help sc-why", role: "note" }, ctx.reason),
    body,
    h("div", { class: "sr", role: "status", "aria-live": "polite" }));
}

// A change of the note, as ops on the model (or a function of the fresh model: ops that follow the text as it is now).
function write(ctx, ops, hint = {}) {
  const { opts, lang } = ctx;
  if (!opts.edit) return false;
  let failed = null, foreign = false, newBody = null, focus = hint.focus || null;
  const ok = opts.edit(opts.line, (body) => {
    if (norm(unmarked(body)) !== ctx.code) { failed = "글이 바뀌어 다시 그렸습니다."; return null; }
    const fresh = S.parse(body, lang);
    if (fresh.limit) return null;
    const list = typeof ops === "function" ? ops(fresh) : ops;
    if (!list || !list.length) return null;
    foreign = fresh.form !== "native" && !(fresh.form === "tasks" && list.length === 1 && list[0].kind === "set" && list[0].field === "checked");
    newBody = S.applyAll(fresh, list);
    if (newBody === null) return null;
    if (hint.track !== undefined) focus = trackFocus(fresh, newBody, list, hint);
    const change = S.diff(body, newBody);
    // the page is drawn again as the change is made: what the new view should do is ready before it
    if (change) pending = { key: keyOf(newBody, lang, opts), say: hint.say || "", focus };
    return change && { at: change.at, del: change.del, ins: change.ins };
  });
  if (failed) { pending = null; toast(failed); return false; }
  if (!ok || newBody === null) { pending = null; return false; }
  ctx.code = norm(unmarked(newBody));
  if (hint.say) ctx.say(hint.say);
  if (foreign) toast("목록을 보드 형식으로 바꿨습니다 · 실행 취소로 되돌릴 수 있습니다");
  return true;
}

// Where the focus goes after a change: the same card (it may have moved), or the one that took its place.
function trackFocus(fresh, newBody, list, hint) {
  const { part, item } = hint.track;
  const after = S.parse(newBody, fresh.lang);
  const kinds = new Set(list.map((o) => o.kind));
  let index = item;
  if (kinds.has("remove")) index = Math.min(item, after.items.length - 1);
  else if (kinds.has("add")) {
    const last = list.filter((o) => o.kind === "add").pop();
    const wanted = S.itemLine({ title: "", ...last.fields });
    index = after.items.findIndex((it) => after.rows[it.line][0] === wanted);
    if (index < 0) index = after.items.length - 1;
  } else if (kinds.has("move")) {
    const old = fresh.items[item];
    const text = old && fresh.rows[old.line][0];
    const matches = after.items.map((it, i) => (after.rows[it.line][0] === text ? i : -1)).filter((i) => i >= 0);
    const want = list.find((o) => o.kind === "move");
    const inTarget = matches.filter((i) => after.items[i].section === want.section);
    index = (inTarget.length ? inTarget : matches).pop() ?? item;
  }
  return index < 0 ? null : `${part}:${index}`;
}

function frame(ctx, model, title) {
  const { st, edit, lang } = ctx;
  const setView = (id) => {
    if (id === ctx.view) return;
    if (edit && model.form === "native") ctx.write([{ kind: "meta", key: "view", value: id }], { say: `${WORDS[id]} 보기로 바꿨습니다`, focus: `view:${id}` });
    else { st.view = id; ctx.carry = { focus: `view:${id}`, say: `${WORDS[id]} 보기로 바꿨습니다` }; ctx.redraw(); }
  };
  const seg = h("div", { class: "sc-seg", role: "radiogroup", "aria-label": "보기" }, VIEW_NAMES.map(([id, label], i) => {
    const on = id === ctx.view;
    return h("button", { type: "button", role: "radio", class: `sc-seg-b${on ? " on" : ""}`, "aria-checked": String(on), tabindex: on ? "0" : "-1",
      "data-sc-focus": `view:${id}`,
      onclick: () => setView(id),
      onkeydown: (e) => {
        const to = { ArrowLeft: i - 1, ArrowUp: i - 1, ArrowRight: i + 1, ArrowDown: i + 1 }[e.key];
        if (to === undefined) return;
        e.preventDefault();
        e.stopPropagation();
        setView(VIEW_NAMES[(to + VIEW_NAMES.length) % VIEW_NAMES.length][0]);
      } }, label);
  }));
  const unit = ctx.unit || st.zoom || model.meta.zoom || "week";
  const zoom = ctx.view === "timeline" && h("button", { type: "button", class: "btn small sc-zoom", "aria-haspopup": "menu", "data-sc-focus": "zoom",
    onclick: (e) => openMenu(e.currentTarget, UNIT_NAMES.map(([id, label]) => ({ label, key: `sc-zoom-${id}`, radio: true, checked: id === unit,
      onSelect: () => {
        if (edit && model.form === "native") ctx.write([{ kind: "meta", key: "zoom", value: id }], { say: `단위를 ${label}(으)로 바꿨습니다`, focus: "zoom" });
        else { st.zoom = id; st.left = null; ctx.carry = { focus: "zoom" }; ctx.redraw(); }
      } }))) },
  `단위: ${UNIT_NAMES.find(([id]) => id === unit)?.[1] || "주"}`, icon("chev-down", "chev"));
  const word = lang === "kanban" ? "열" : "묶음";
  const add = edit && btn("카드", () => ctx.openCard(null, { section: model.sections.length ? 0 : -1 }), { glyph: "plus", kind: "small", attrs: { "aria-label": "카드 추가", "data-key": "sc-add" } });
  const more = h("button", { type: "button", class: "btn quiet small iconbtn", "aria-label": "일정 메뉴", "aria-haspopup": "menu", "data-sc-focus": "more",
    onclick: (e) => openMenu(e.currentTarget, [
      edit && { label: `${word} 추가`, icon: "plus", key: "sc-addsec", onSelect: async () => {
        if (model.sections.length >= S.LIMITS.sections) { toast(`${word}은 ${S.LIMITS.sections}개까지 만들 수 있습니다.`); return; }
        const name = await askName({ title: `${word} 추가`, label: "이름", value: "", ok: "추가" });
        if (name) ctx.write([{ kind: "sectionAdd", name }], { say: `${name} ${word}을 추가했습니다`, focus: "more" });
      } },
      edit && "sep",
      { label: "마크다운으로 편집", icon: "edit", key: "sc-source", onSelect: () => ctx.opts.source?.() },
      model.unknown.length > 0 && { label: `읽지 못한 줄 ${model.unknown.length}개`, key: "sc-unknown", onSelect: () => ctx.opts.source?.() },
      { label: "지원하는 문법", icon: "help", key: "sc-syntax", onSelect: syntaxHelp },
    ].filter(Boolean)) }, icon("more"));
  return h("div", { class: "sc-head" },
    h("div", { class: "sc-title" }, title && cut(title, 120)),
    h("div", { class: "sc-tools" }, seg, zoom, add, edit && more));
}

// ---- 보드 ------------------------------------------------------------------------------------------------------------

function columnsOf(model) {
  const out = [];
  if (model.items.some((it) => it.section < 0)) out.push({ section: -1, name: "미분류" });
  model.sections.forEach((s, i) => out.push({ section: i, name: s.name }));
  return out;
}

function chipsOf(ctx, model, item) {
  const { today } = ctx;
  const out = [];
  for (const label of item.labels) out.push(h("span", { class: `sc-chip sc-l${S.labelTone(label)}` }, cut(label, 30)));
  for (const who of item.assignees) out.push(h("span", { class: "sc-who" }, `@${cut(who, 40)}`));
  if (item.end || item.start) {
    const late = S.overdue(model, item, today);
    const text = item.start && item.start !== item.end && !item.warn.includes("range") ? `${dayLabel(item.start, today)} ~ ${dayLabel(item.end, today)}` : dayLabel(item.end || item.start, today);
    out.push(h("span", { class: `sc-date${late ? " late" : ""}` }, late && h("span", { class: "sc-late" }, "기한 지남 "), text));
    if (item.warn.includes("range")) out.push(h("span", { class: "sc-warn" }, "날짜 확인"));
  }
  if (item.priority && item.priority !== "mid") out.push(h("span", { class: `sc-pri ${item.priority}` }, PRIORITY_WORD[item.priority]));
  if (item.checks.length) out.push(h("span", { class: "sc-count" }, `${item.checks.filter((c) => c.done).length}/${item.checks.length}`));
  if (item.progress !== null) out.push(h("span", { class: "sc-pct" }, `${item.progress}%`));
  return out;
}

export function cardLabel(ctx, model, item, column) {
  const bits = [cut(item.title, 80) || "제목 없음"];
  if (column) bits.push(column);
  if (item.milestone) bits.push("마일스톤");
  if (S.isDone(model, item)) bits.push("끝남");
  if (S.overdue(model, item, ctx.today)) bits.push("기한 지남");
  if (item.end) bits.push(item.start && item.start !== item.end ? `${dayLabel(item.start, ctx.today)}부터 ${dayLabel(item.end, ctx.today)}까지` : `마감 ${dayLabel(item.end, ctx.today)}`);
  if (item.assignees.length) bits.push(`담당 ${item.assignees.join(", ")}`);
  if (item.progress !== null) bits.push(`${item.progress}%`);
  return bits.join(", ");
}

function boardNode(ctx) {
  const { model, edit, st } = ctx;
  const cols = columnsOf(model);
  const items = model.items;
  const columnNames = new Map(cols.map((c) => [c.section, c.name]));
  const colEls = [];
  const mains = [];   // per column: the card buttons in order

  const move = (index, section, before, say) => {
    const it = items[index];
    ctx.write([{ kind: "move", item: index, section, before }], { say: say || `${eul(`'${cut(it.title, 40)}'`)} ${columnNames.get(section)} ${model.lang === "kanban" ? "열" : "묶음"}로 옮겼습니다`, track: { item: index, part: "card" } });
  };
  const neighbour = (colIndex, cardIndex, to) => {   // Alt+←/→: the column beside it, at the same place or the end
    const target = cols[colIndex + to];
    if (!target) return;
    const there = items.map((it, i) => (it.section === target.section ? i : -1)).filter((i) => i >= 0);
    const before = there[cardIndex] ?? null;
    move(mains[colIndex][cardIndex].index, target.section, before);
  };
  const remove = (index) => {
    const it = items[index];
    if (!ctx.write([{ kind: "remove", item: index }], { say: "카드를 지웠습니다", track: { item: index, part: "card" } })) return;
    toast("카드를 지웠습니다", { action: { label: "실행 취소", onclick: () => ctx.opts.undo?.(false) } });
    void it;
  };

  const roveTo = (button) => {
    for (const list of mains) for (const m of list) m.button.setAttribute("tabindex", m.button === button ? "0" : "-1");
  };
  const keys = (e, colIndex, cardIndex) => {
    const here = mains[colIndex][cardIndex], mod = e.ctrlKey || e.metaKey;
    if (mod && !e.altKey && (e.code === "KeyZ" || e.code === "KeyY")) {
      e.preventDefault();
      e.stopPropagation();
      ctx.opts.undo?.(e.code === "KeyY" || e.shiftKey);
      return;
    }
    if (mod) return;
    const focusAt = (c, i) => {
      const list = mains[c];
      if (!list || !list.length) return;
      const target = list[Math.max(0, Math.min(i, list.length - 1))];
      roveTo(target.button);
      target.button.focus();
    };
    if (e.altKey && !e.shiftKey && edit) {
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); e.stopPropagation(); neighbour(colIndex, cardIndex, e.key === "ArrowLeft" ? -1 : 1); return; }
      if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        e.preventDefault();
        e.stopPropagation();
        const list = mains[colIndex], up = e.key === "ArrowUp";
        if (up && cardIndex === 0) return;
        if (!up && cardIndex === list.length - 1) return;
        const before = up ? list[cardIndex - 1].index : (list[cardIndex + 2]?.index ?? null);
        move(here.index, cols[colIndex].section, before, `'${cut(items[here.index].title, 40)}' 카드를 ${up ? "위" : "아래"}로 옮겼습니다`);
      }
      return;
    }
    if (e.altKey || e.shiftKey) return;
    switch (e.key) {
      case "ArrowDown": e.preventDefault(); e.stopPropagation(); focusAt(colIndex, cardIndex + 1); break;
      case "ArrowUp": e.preventDefault(); e.stopPropagation(); focusAt(colIndex, cardIndex - 1); break;
      case "ArrowRight": case "ArrowLeft": {
        e.preventDefault();
        e.stopPropagation();
        let c = colIndex + (e.key === "ArrowRight" ? 1 : -1);
        while (mains[c] && !mains[c].length) c += e.key === "ArrowRight" ? 1 : -1;
        if (mains[c]) focusAt(c, cardIndex);
        break;
      }
      case "Home": e.preventDefault(); e.stopPropagation(); focusAt(colIndex, 0); break;
      case "End": e.preventDefault(); e.stopPropagation(); focusAt(colIndex, mains[colIndex].length - 1); break;
      case "Enter": e.preventDefault(); e.stopPropagation(); ctx.openCard(here.index); break;
      case " ": {
        e.preventDefault();
        e.stopPropagation();
        const it = items[here.index];
        if (edit && it.checked !== null) ctx.write([{ kind: "set", item: here.index, field: "checked", value: !it.checked }], { say: it.checked ? "체크를 풀었습니다" : "체크했습니다", track: { item: here.index, part: "card" } });
        break;
      }
      case "Delete": if (edit) { e.preventDefault(); e.stopPropagation(); remove(here.index); } break;
      case "ContextMenu": case "F10": if (e.key === "ContextMenu" || e.shiftKey) { e.preventDefault(); e.stopPropagation(); here.more?.click(); } break;
      default:
    }
  };

  // dragging a card
  const drag = (e, li, index) => {
    if (!edit || e.target.closest(".sc-more, .sc-lnk, input")) return;
    let line = null, over = null, auto = null;
    const scroller = ctx.host.querySelector(".sc-scroll");
    const where = (x, y) => {
      let best = null, gap = Infinity;
      for (const col of colEls) {
        const r = col.el.getBoundingClientRect();
        const d = x < r.left ? r.left - x : x > r.right ? x - r.right : 0;
        if (d < gap) { gap = d; best = col; }
      }
      if (!best) return null;
      const cards = [...best.list.querySelectorAll(":scope > .sc-card:not(.dragging)")];
      let before = null, anchor = null;
      for (const c of cards) { const r = c.getBoundingClientRect(); if (y < r.top + r.height / 2) { before = Number(c.getAttribute("data-item")); anchor = c; break; } }
      return { col: best, before, anchor };
    };
    const draw = () => {
      if (!line) line = h("li", { class: "sc-drop", "aria-hidden": "true" });
      if (over?.anchor) over.anchor.before(line); else over?.col.list.append(line);
    };
    follow(li, e, {
      begin: () => { li.classList.add("dragging"); ctx.host.classList.add("sc-dragging"); },
      move: (dx, dy, ev) => {
        li.style.setProperty("--sc-dx", `${dx}px`);
        li.style.setProperty("--sc-dy", `${dy}px`);
        over = where(ev.clientX, ev.clientY);
        draw();
        clearTimeout(auto);
        const r = scroller?.getBoundingClientRect();
        if (r && (ev.clientX < r.left + 40 || ev.clientX > r.right - 40)) auto = setInterval(() => { scroller.scrollLeft += ev.clientX < r.left + 40 ? -14 : 14; }, 30);
        else { clearInterval(auto); }
      },
      finish: () => {
        clearInterval(auto);
        const target = over;
        end();
        if (target) move(index, target.col.section, target.before);
      },
      cancel: () => { clearInterval(auto); end(); },
    });
    const end = () => {
      line?.remove();
      li.classList.remove("dragging");
      li.style.removeProperty("--sc-dx");
      li.style.removeProperty("--sc-dy");
      ctx.host.classList.remove("sc-dragging");
    };
  };

  const moveMenu = (anchor, index) => openMenu(anchor, [
    { label: "열기", icon: "edit", key: "sc-open", onSelect: () => ctx.openCard(index) },
    ...(edit ? [{ label: "옮기기", sub: undefined, disabled: true, key: "sc-moveto" },
      ...cols.map((c) => ({ label: c.name, key: `sc-m-${c.section}`, check: true, checked: items[index].section === c.section, onSelect: () => move(index, c.section, null) })),
      "sep", { label: "지우기", icon: "trash", danger: true, key: "sc-del", onSelect: () => remove(index) }] : []),
  ]);

  const board = h("div", { class: "sc-board" });
  cols.forEach((col, colIndex) => {
    const inside = items.map((it, i) => (it.section === col.section ? i : -1)).filter((i) => i >= 0);
    const list = h("ul", { class: "sc-list", role: "list", "aria-label": `${col.name} 카드` });
    mains.push([]);
    inside.forEach((index, cardIndex) => {
      const item = items[index];
      const main = h("button", { type: "button", class: "sc-main", tabindex: "-1", "data-sc-focus": `card:${index}`,
        "aria-label": cardLabel(ctx, model, item, col.name),
        onclick: () => { if (!justDragged) ctx.openCard(index); },
        onkeydown: (e) => keys(e, colIndex, mains[colIndex].findIndex((m) => m.index === index)),
        onfocus: (e) => roveTo(e.currentTarget) },
      h("span", { class: "sc-ttl" }, item.milestone && h("span", { class: "sc-ms-mark", "aria-hidden": "true" }, "◆ "), cut(item.title) || "제목 없음"),
      (item.labels.length || item.assignees.length || item.end || item.start || item.priority || item.checks.length || item.progress !== null)
        && h("span", { class: "sc-meta" }, chipsOf(ctx, model, item)));
      const more = h("button", { type: "button", class: "sc-more iconbtn", tabindex: "-1", "aria-label": "카드 메뉴", "aria-haspopup": "menu",
        onclick: (e) => moveMenu(e.currentTarget, index) }, icon("more"));
      const link = item.link && ctx.opts.open && h("button", { type: "button", class: "sc-lnk iconbtn", tabindex: "-1", "aria-label": `연결 노트: ${cut(item.link.split("|")[0], 60)}`,
        onclick: () => ctx.opts.open?.(item.link.split("|")[0].split("#")[0]) }, icon("link"));
      const li = h("li", { class: `sc-card${S.isDone(model, item) ? " done" : ""}`, "data-item": String(index) },
        main, link, more);
      li.addEventListener("pointerdown", (e) => drag(e, li, index));
      mains[colIndex].push({ index, button: main, more });
      list.append(li);
    });
    const count = inside.length;
    let foot = null;
    if (edit) {
      const addBox = h("div", { class: "sc-addbox" });
      const open = () => {
        const input = h("input", { type: "text", class: "input sc-addin", "aria-label": `${col.name}에 카드 추가`, placeholder: "카드 제목", autocomplete: "off", maxlength: "200" });
        input.addEventListener("keydown", (ev) => {
          ev.stopPropagation();
          if (ev.isComposing || ev.keyCode === 229) return;
          if (ev.key === "Escape") { ev.preventDefault(); addBox.replaceChildren(trigger); trigger.focus(); }
          if (ev.key === "Enter") {
            ev.preventDefault();
            const title = input.value.replace(/\s+/g, " ").trim();
            if (!title) return;
            ctx.write([{ kind: "add", section: col.section, fields: { title } }], { say: `${eul(`'${cut(title, 40)}'`)} ${col.name}에 추가했습니다`, focus: `adding:${col.section}` });
          }
        });
        addBox.replaceChildren(input);
        input.focus();
      };
      const trigger = btn("카드 추가", open, { glyph: "plus", kind: "quiet small", attrs: { "data-sc-focus": `adding:${col.section}`, "aria-label": `${col.name}에 카드 추가` } });
      addBox.append(trigger);
      ctx.openAdd = ctx.openAdd || {};
      ctx.openAdd[col.section] = open;
      foot = addBox;
    }
    const head = h("header", { class: "sc-col-head" },
      h("h4", { class: "sc-col-name" }, cut(col.name, 60)), h("span", { class: "sc-col-n" }, String(count)),
      edit && col.section >= 0 && h("button", { type: "button", class: "sc-colmenu iconbtn", "aria-label": `${col.name} 열 메뉴`, "aria-haspopup": "menu",
        onclick: (e) => openMenu(e.currentTarget, [
          { label: "이름 바꾸기", icon: "edit", key: "sc-rename", onSelect: async () => {
            const name = await askName({ title: "이름 바꾸기", label: "이름", value: col.name });
            if (name && name !== col.name) ctx.write([{ kind: "sectionRename", section: col.section, name }], { say: `이름을 ${name}(으)로 바꿨습니다` });
          } },
          { label: "왼쪽으로", icon: "left", key: "sc-left", disabled: col.section === 0, onSelect: () => ctx.write([{ kind: "sectionMove", section: col.section, to: col.section - 1 }], { say: `${col.name} 열을 왼쪽으로 옮겼습니다` }) },
          { label: "오른쪽으로", icon: "right", key: "sc-right", disabled: col.section === model.sections.length - 1, onSelect: () => ctx.write([{ kind: "sectionMove", section: col.section, to: col.section + 1 }], { say: `${col.name} 열을 오른쪽으로 옮겼습니다` }) },
          "sep",
          { label: "열 지우기", icon: "trash", danger: true, key: "sc-delcol", onSelect: () => {
            if (inside.length) { toast("카드가 있는 열은 지울 수 없습니다."); return; }
            ctx.write([{ kind: "sectionRemove", section: col.section }], { say: `${col.name} 열을 지웠습니다` });
          } },
        ]) }, icon("more")));
    const el = h("section", { class: "sc-col", "data-section": String(col.section), "aria-label": `${col.name} ${count}개` }, head, list,
      !count && h("p", { class: "sc-none" }, "카드가 없습니다."), foot);
    colEls.push({ el, list, section: col.section });
    board.append(el);
  });
  // one card in the tab order: the one that had focus, else the first
  const firstMain = mains.flat()[0];
  if (firstMain) firstMain.button.setAttribute("tabindex", "0");
  if (!items.length) {
    return h("div", { class: "sc-empty" }, h("p", { class: "sc-none" }, "카드가 없습니다."),
      edit && btn("카드", () => ctx.openCard(null, { section: model.sections.length ? 0 : -1 }), { glyph: "plus", kind: "small" }));
  }
  const scroller = h("div", { class: "sc-scroll", "data-scroll": "sc-board", tabindex: "-1" }, board);
  scroller.addEventListener("scroll", () => { st.left = scroller.scrollLeft; }, { passive: true });
  if (st.left) ctx.later(() => { scroller.scrollLeft = st.left; });
  // a column of the board that asked for its input to be open (the card was added, the input stays)
  if (ctx.pending?.focus?.startsWith("adding:")) {
    const section = Number(ctx.pending.focus.slice(7));
    queueMicrotask(() => ctx.openAdd?.[section]?.());
    ctx.pending = { ...ctx.pending, focus: null };
  }
  return scroller;
}

// ---- 표 --------------------------------------------------------------------------------------------------------------

export function tableNode(ctx) {
  const { model, edit, today } = ctx;
  const shown = model.items.slice(0, S.LIMITS.items);
  if (!shown.length) return h("div", { class: "sc-empty" }, h("p", { class: "sc-none" }, model.lang === "kanban" ? "카드가 없습니다." : "항목이 없습니다."));
  const sectionWord = model.lang === "kanban" ? "열" : "묶음";
  const has = (f) => shown.some(f);
  const cols = [
    ["제목", () => true, (it, i) => (edit ? h("button", { type: "button", class: "sc-link", "data-sc-focus": `row:${i}`, onclick: () => ctx.openCard(i) }, cut(it.title) || "제목 없음") : cut(it.title) || "제목 없음")],
    [sectionWord, (it) => it.section >= 0 || model.sections.length > 0, (it) => (it.section >= 0 ? model.sections[it.section].name : "미분류")],
    ["담당자", (it) => it.assignees.length, (it) => it.assignees.join(", ")],
    ["라벨", (it) => it.labels.length, (it) => it.labels.map((l) => h("span", { class: `sc-chip sc-l${S.labelTone(l)}` }, cut(l, 30)))],
    ["시작일", (it) => it.start, (it) => dayLabel(it.start, today)],
    ["마감일", (it) => it.end, (it) => h("span", { class: S.overdue(model, it, today) ? "sc-date late" : "sc-date" }, S.overdue(model, it, today) && h("span", { class: "sc-late" }, "기한 지남 "), dayLabel(it.end, today))],
    ["우선순위", (it) => it.priority, (it) => PRIORITY_WORD[it.priority]],
    ["진행률", (it) => it.progress !== null, (it) => `${it.progress}%`],
  ].filter(([name, test]) => name === "제목" || has(test));
  const table = h("table", { class: "sc-table" },
    h("thead", null, h("tr", null, cols.map(([name]) => h("th", { scope: "col" }, name)))),
    h("tbody", null, shown.map((it, i) => h("tr", null, cols.map(([, , cell]) => h("td", null, cell(it, i)))))));
  return h("div", { class: "sc-scroll sc-tablewrap", "data-scroll": "sc-table", tabindex: "0", role: "region", "aria-label": "일정 표" }, table);
}

export { timelineNode } from "./scheduletimeline.js";
export const boardView = boardNode;
