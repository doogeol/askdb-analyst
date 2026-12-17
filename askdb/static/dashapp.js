// 대시보드의 웹 앱 카드 (design-dashboard-tree §5, docs/dash-contract.md "Web app cards"): one HTML page made in a
// conversation, pasted or loaded from a file, run in the card on a press. What is shown first is a placeholder: no
// script runs before this PC agreed to run exactly the card's current version (the server keeps the agreement and
// refuses `/run` without it). A running frame is the chat's (ask.js runFrame): scripts and forms only, opaque origin,
// no network. It is dropped when the card leaves the screen, the tab is hidden, the page is left or edit mode starts;
// it comes back from the start when the card is seen again. Messages from it are words for the card's list, nothing more.
//
// Exports: pinApp(app, cid, entryId, n, title, open)  the chat's 대시보드에 고정 for a page block of an answer.
// Registers the card type "app" in dashcards.js (board.js imports this file after dashcards.js).
import { h, btn, icon, fill, openDialog, confirmDialog, codeBlock, toast, busy, downloadFrom, num, bytes as sizeText } from "./ui.js";
import { register } from "./dashcards.js";
import { runFrame, APP_DATA_WARN } from "./ask.js";
import * as diffView from "./diff.js";
import { fitId, fitReader } from "./appfit.js";
import { accept, byWord, warningLines, unifiedDiff, frameId, utf8Bytes } from "./dashappmsg.js";

const MAX = 512 * 1024;  // htmlapp.MAX_APP
const LINES = 30;  // error lines kept in a card
const SILENT = 6000;  // ms without a beat from a visible running app before it is called stuck
const WATCH = 2000;
const MAX_DATA = 6;
const TOO_BIG = "앱은 512KB까지입니다.";
const OFF_NOTE = "스크립트는 꺼져 있습니다. 실행을 누르면 격리된 칸에서 켜집니다. 네트워크·저장소·페이지 이동은 막혀 있습니다.";
const PAUSED_NOTE = "화면 밖이라 멈췄습니다. 다시 보이면 처음부터 다시 시작합니다(앱 안의 상태는 사라집니다).";
const AGAIN_NOTE = "저장해도 실행하려면 다시 동의가 필요합니다.";
// Printed in place of an app that is not running (a running frame prints as it is: that is its picture).
const PRINT_NOTE = "앱 화면은 PDF 내보내기에서 들어갑니다";

const short = (iso) => String(iso || "").slice(0, 16).replace("T", " ");
const appUrl = (env, card) => `${env.app.base()}/dash/b/${env.page.id}/cards/${card.id}/app`;
const keyOf = (env, card) => `${env.page.id}|${card.id}|${card.current}|${(card.data || []).join(",")}`;

// --- what this page holds: the card's answer of GET {a} (with the agreement), the frames that run ----------------------

const infos = new Map();  // keyOf -> info, for the page's life
const held = new Set();  // card ids the person stopped: not started again by sight until 실행
const live = new Map();  // card body element -> its controller
const frames = new Map();  // running frame -> {card: controller, fid, active, fit: reader of its size messages}
const fitHeights = new Map();  // card id -> the height (px) its page last reported it wants

// 내용에 맞추기 (docs/design-dash-grid.md 5.7): the height the page of this card reported, or null before it has.
export const fitHeight = (cardId) => fitHeights.get(cardId) ?? null;
let watching = null, sight = null;

async function infoOf(ctl, { fresh = false } = {}) {
  if (!fresh && infos.has(ctl.key)) return infos.get(ctl.key);
  const got = await ctl.env.app.api(ctl.a);
  infos.set(ctl.key, got);
  return got;
}

const agreed = (ctl) => {
  const info = infos.get(ctl.key);
  return !!(info && info.current === ctl.card.current && info.consent?.run);
};

addEventListener("message", (e) => {
  // A size report of a running frame (its own window, an opaque origin, its own id) is kept for 내용에 맞추기 and is nothing else.
  if (e.source && e.origin === "null") {
    for (const [frame, entry] of frames) {
      if (e.source !== frame.contentWindow) continue;
      const reading = entry.fit?.(e.data);
      if (reading) fitHeights.set(entry.card.card.id, reading.height);
      break;
    }
  }
  const got = accept(frames, e);
  if (!got) return;
  const ctl = got.card;
  if (got.kind === "tick") { ctl.beat = Date.now(); ctl.stuck.hidden = true; return; }
  ctl.say(got.kind, got.text);
});

document.addEventListener("visibilitychange", () => { for (const ctl of live.values()) ctl.update(); });

function observer() {
  if (!sight && typeof IntersectionObserver === "function") {
    sight = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const ctl = live.get(entry.target);
        if (!ctl) continue;
        ctl.inView = entry.isIntersecting;
        ctl.update();
      }
    }, { threshold: 0.01 });
  }
  return sight;
}

// A card drawn over (a repaint, another dashboard, the page left) takes its frame and its observers with it.
function watch() {
  if (watching) return;
  watching = setInterval(() => {
    const now = Date.now();
    for (const [element, ctl] of live) {
      if (element.isConnected) ctl.connected = true;
      if ((ctl.connected && !element.isConnected) || (!ctl.connected && now - ctl.made > 10000)) { ctl.destroy(); continue; }
      if (ctl.frame && ctl.showing() && now - ctl.beat > SILENT) ctl.stuck.hidden = false;
    }
    if (!live.size) { clearInterval(watching); watching = null; }
  }, WATCH);
}

// --- the card ------------------------------------------------------------------------------------------------------

function appBody(card, env) {
  if (env.editing) {
    return h("div", { class: "dap dap-editing" },
      h("div", { class: "dap-idle" },
        h("p", { class: "dap-note" }, icon("window"), "편집 중에는 앱을 실행하지 않습니다."),
        card.fresh && h("p", { class: "dap-desc" }, "저장하면 만들어집니다."),
        card.next && h("p", { class: "dap-desc" }, "저장하면 새 버전이 올라갑니다. 실행하려면 다시 동의가 필요합니다.")),
      h("p", { class: "dap-print" }, `${card.title || "웹 앱"} · ${PRINT_NOTE}`));
  }
  const ctl = { card, env, a: appUrl(env, card), key: keyOf(env, card), frame: null, fid: null, state: "off", beat: 0, loads: 0,
    inView: false, connected: false, made: Date.now(), dropped: 0, asked: false };
  const chip = h("span", { class: "chip dap-chip" });
  const runBtn = btn("▶ 실행", (e) => (ctl.frame ? halt(ctl) : busy(e.currentTarget, () => start(ctl))), {
    kind: "small primary", attrs: { "data-key": `dap-run-${card.id}` } });
  const codeBtn = btn("코드 보기", () => showCode(ctl), { kind: "quiet small", glyph: "code", attrs: { "data-key": `dap-code-${card.id}` } });
  const bigBtn = btn("큰 창으로", () => big(!wrap.classList.contains("dap-big")), {
    kind: "quiet small", glyph: "full", attrs: { "data-key": `dap-big-${card.id}`, "aria-pressed": "false" } });
  const desc = h("p", { class: "dap-desc" }, card.description || "");
  const note = h("p", { class: "dap-note" });
  const dataNote = h("p", { class: "dap-data" }, card.data?.length ? `데이터 ${num(card.data.length)}개 연결` : "");
  const idle = h("div", { class: "dap-idle" }, desc, note, dataNote);
  const stage = h("div", { class: "dap-stage" }, idle);
  const stuck = h("p", { class: "dap-stuck", role: "status", hidden: true }, icon("warn"), "앱이 응답하지 않습니다. 중지를 누르면 멈춥니다.");
  const lines = h("ol", { class: "dap-log-lines" });
  const more = h("p", { class: "dap-log-more", hidden: true });
  // Folded to one line: the app keeps the room of its card (a small card still shows the frame).
  const count = h("span", { class: "dap-log-count" });
  const log = h("details", { class: "dap-log", hidden: true },
    h("summary", { class: "dap-log-head" }, "앱이 알린 오류와 막힌 동작 ", count),
    h("div", { role: "log", "aria-label": "앱 오류" }, lines, more));
  const wrap = h("div", { class: "dap" },
    h("div", { class: "dap-bar" }, chip, runBtn, codeBtn, bigBtn), stuck, stage, log,
    h("p", { class: "dap-print" }, `${card.title || "웹 앱"} · ${PRINT_NOTE}`));
  Object.assign(ctl, { wrap, stage, idle, stuck, chip, runBtn });

  ctl.showing = () => document.visibilityState === "visible" && ctl.inView;
  ctl.say = (kind, text) => {
    if (lines.childElementCount >= LINES) {
      ctl.dropped += 1;
      more.hidden = false;
      more.textContent = `외 ${num(ctl.dropped)}건`;
      return;
    }
    lines.append(h("li", { class: kind === "error" ? "dap-log-error" : null }, String(text).slice(0, 300)));
    count.textContent = `${num(lines.childElementCount)}건`;
    log.hidden = false;
  };
  ctl.clearLog = () => { lines.replaceChildren(); count.textContent = ""; log.hidden = more.hidden = true; log.open = false; ctl.dropped = 0; };
  ctl.draw = () => {
    const on = !!ctl.frame;
    chip.textContent = on ? "웹 앱 · 격리 실행 중" : ctl.state === "paused" ? "멈춤" : "웹 앱 · 꺼짐";
    chip.classList.toggle("accent", on);
    wrap.classList.toggle("dap-on", on);
    runBtn.textContent = on ? "중지" : "▶ 실행";
    runBtn.setAttribute("aria-label", on ? `앱 중지: ${card.title}` : `앱 실행: ${card.title}`);
    note.textContent = ctl.state === "paused" ? PAUSED_NOTE : OFF_NOTE;
    if (!on) { stuck.hidden = true; if (wrap.classList.contains("dap-big")) big(false); }
  };
  // Seen for the first time: the card's answer (and this PC's agreement) is asked once; then what is wanted happens.
  ctl.update = () => {
    const wanted = ctl.showing();
    if (ctl.frame && !wanted) { pause(ctl); return; }
    if (!wanted || ctl.frame) return;
    if (!ctl.asked) {
      ctl.asked = true;
      infoOf(ctl).then((info) => {
        if (!desc.textContent && info.description) desc.textContent = info.description;
        ctl.update();
      }).catch(() => {});
      return;
    }
    if (agreed(ctl) && !held.has(card.id) && !infos.get(ctl.key)?.scan?.too_big) run(ctl);
  };
  ctl.destroy = () => {
    stopFrame(ctl);
    big(false);
    sight?.unobserve(wrap);
    live.delete(wrap);
  };

  const onKey = (e) => { if (e.key === "Escape") big(false); };
  // The body goes to the top layer (a manual popover): moved in the page, the frame would load again.
  function big(on) {
    if (on === wrap.classList.contains("dap-big")) return;
    if (on) {
      wrap.setAttribute("popover", "manual");
      wrap.showPopover?.();
    } else if (wrap.hasAttribute("popover")) {
      if (wrap.matches(":popover-open")) wrap.hidePopover();
      wrap.removeAttribute("popover");
    }
    wrap.classList.toggle("dap-big", on);
    bigBtn.setAttribute("aria-pressed", String(on));
    bigBtn.lastChild.textContent = on ? "작게 보기" : "큰 창으로";
    if (on) document.addEventListener("keydown", onKey);
    else document.removeEventListener("keydown", onKey);
  }

  live.set(wrap, ctl);
  observer()?.observe(wrap);
  if (!sight) ctl.inView = true;
  watch();
  ctl.draw();
  if (!sight) queueMicrotask(() => ctl.update());
  return wrap;
}

function stopFrame(ctl) {
  if (ctl.frame) frames.delete(ctl.frame);
  ctl.frame = null;
  ctl.fid = null;
  fill(ctl.stage, ctl.idle);
}

function run(ctl) {
  stopFrame(ctl);
  const { card } = ctl;
  const consent = infos.get(ctl.key)?.consent || {};
  const fid = frameId(crypto.getRandomValues(new Uint8Array(16)));
  const data = !!consent.data && !!card.data?.length;
  ctl.fid = fid;
  ctl.loads = 0;
  ctl.beat = Date.now();
  ctl.state = "run";
  ctl.clearLog();
  const fit = fitId();
  const frame = runFrame(ctl.a, `?v=${encodeURIComponent(card.current)}${data ? "&data=1" : ""}&fit=${fit}`, {
    title: `웹 앱: ${card.title}`,
    // A second load is the page navigating (refused by askdb's frame-src, or a reload the guard refuses): the frame goes.
    onload: () => { if (ctl.fid === fid && ++ctl.loads > 1) halt(ctl, "앱이 다른 페이지로 이동하려 해서 멈췄습니다."); },
  });
  frames.set(frame, { card: ctl, fid, active: () => ctl.fid, fit: fitReader(fit) });
  ctl.frame = frame;
  fill(ctl.stage, frame);
  ctl.draw();
}

function pause(ctl) {
  stopFrame(ctl);
  ctl.state = "paused";
  ctl.draw();
}

function halt(ctl, why) {
  const focused = ctl.wrap.contains(document.activeElement);
  stopFrame(ctl);
  held.add(ctl.card.id);
  ctl.state = "off";
  if (why) ctl.say("blocked", why);
  ctl.draw();
  if (focused) ctl.runBtn.focus({ preventScroll: true });
}

// 실행 pressed: the agreement first (once per version, on this PC), then the frame.
async function start(ctl) {
  let info;
  try {
    info = await infoOf(ctl);
  } catch (failure) { toast(failure.message || "앱을 불러오지 못했습니다"); return; }
  if (info.scan?.too_big) { toast(TOO_BIG); return; }
  if (!agreed(ctl)) {
    const answer = await agree(ctl);
    if (!answer) return;
    try {
      const got = await ctl.env.app.api(`${ctl.a}/consent`, "POST", { v: ctl.card.current, data: answer.data });
      infos.set(ctl.key, { ...info, consent: { run: true, data: !!got.data } });
    } catch (failure) {
      if (failure.code === "changed" || failure.status === 409) { toast("앱이 바뀌었습니다. 새로 불러옵니다."); ctl.env.reload(); return; }
      toast(failure.message || "실행 허락을 저장하지 못했습니다");
      return;
    }
  }
  held.delete(ctl.card.id);
  if (!ctl.wrap.isConnected) return;
  run(ctl);
  ctl.runBtn.focus({ preventScroll: true });
}

// The agreement: what runs and how it is walled in; the rows only after a tick and a second yes.
function agree(ctl) {
  const { card } = ctl;
  return new Promise((resolve) => {
    let answer = null;
    const source = h("div", { class: "dap-source", hidden: true });
    const toggle = btn("코드 보기", (e) => busy(e.currentTarget, async () => {
      if (!source.childElementCount) {
        try {
          const got = await ctl.env.app.api(`${ctl.a}?source=1`);
          fill(source, codeBlock(got.source || "", { lang: "html", key: `dap-agree-${card.id}` }));
        } catch (failure) { dialog.setError(failure); return; }
      }
      source.hidden = !source.hidden;
      toggle.setAttribute("aria-expanded", String(!source.hidden));
      toggle.lastChild.textContent = source.hidden ? "코드 보기" : "코드 닫기";
    }), { kind: "quiet small", glyph: "code", attrs: { "aria-expanded": "false" } });
    const hasData = !!card.data?.length;
    const tick = hasData && h("input", { type: "checkbox", onchange: () => { warn.hidden = !tick.checked; } });
    const warn = hasData && h("p", { class: "dap-warn", role: "note", hidden: true }, icon("warn"), APP_DATA_WARN);
    const ok = h("button", { type: "submit", class: "btn primary" }, "실행");
    const dialog = openDialog({
      title: "앱 실행",
      body: [h("p", null, "이 앱은 대화에서 만들어진 코드입니다. 이 PC에서 격리된 상태로 실행합니다."),
        h("p", null, "네트워크·저장소·페이지 이동은 막혀 있습니다."),
        h("div", { class: "row" }, toggle), source,
        hasData && h("label", { class: "check" }, tick, h("span", null, "연결한 카드의 표를 앱에 넣기")), warn || null,
        h("p", { class: "help" }, "새 버전이 올라오면 다시 묻습니다. ⋯ 메뉴의 ‘실행 허락 취소’로 거둘 수 있습니다.")],
      footer: [btn("취소", () => dialog.close()), ok],
      onSubmit: () => { answer = { data: !!tick?.checked }; dialog.close(); },
      onClose: async () => {
        if (answer?.data) {
          const yes = await confirmDialog({ title: "앱에 표를 넣을까요?", text: APP_DATA_WARN, ok: "표를 넣고 실행", danger: true });
          if (!yes) answer = { data: false };
        }
        resolve(answer);
      },
    });
    ok.focus();
  });
}

// --- dialogs of the menu ---------------------------------------------------------------------------------------------

function liveOf(card) {
  for (const ctl of live.values()) if (ctl.card.id === card.id) return ctl;
  return null;
}

const asCtl = (card, env) => liveOf(card) || { card, env, a: appUrl(env, card), key: keyOf(env, card) };

const warningsNode = (scan) => {
  const list = warningLines(scan);
  return list.length ? h("ul", { class: "dap-warnings", "aria-label": "살펴볼 점" }, list.map((text) => h("li", null, icon("warn"), text))) : null;
};

async function showCode(ctl, version = null) {
  const { card, env } = ctl;
  let got;
  try {
    got = await env.app.api(`${ctl.a}?source=1${version ? `&v=${encodeURIComponent(version)}` : ""}`);
  } catch (failure) { toast(failure.message || "코드를 불러오지 못했습니다"); return; }
  const current = !version || version === card.current;
  const dialog = openDialog({
    title: `코드: ${card.title}`, wide: true,
    body: [h("p", { class: "help" }, `${sizeText(got.bytes || 0)}${current ? " · 지금 버전" : ""} · 읽기 전용`), warningsNode(got.scan),
      codeBlock(got.source || "", { lang: "html", key: `dap-code-${card.id}-${got.v || ""}` })],
    footer: [current && btn("내려받기", () => downloadFrom(`${ctl.a}/file`, `${card.title || "app"}.html`), { glyph: "down" }),
      btn("닫기", () => dialog.close())],
  });
}

function versions(card, env) {
  const ctl = asCtl(card, env);
  const list = (card.versions || []).map((v, i) => ({ ...v, last: i === card.versions.length - 1 })).reverse();
  if (!list.length) { toast("버전 기록이 없습니다."); return; }
  const rows = list.map((v, i) => {
    const code = h("div", { class: "dap-source", hidden: true });
    const look = btn("보기", (e) => busy(e.currentTarget, async () => {
      if (!code.childElementCount) {
        try {
          const got = await env.app.api(`${ctl.a}?v=${encodeURIComponent(v.asset)}&source=1`);
          fill(code, codeBlock(got.source || "", { lang: "html", key: `dap-v-${card.id}-${i}` }));
        } catch (failure) { dialog.setError(failure); return; }
      }
      code.hidden = !code.hidden;
      look.setAttribute("aria-expanded", String(!code.hidden));
    }), { kind: "quiet small", attrs: { "aria-expanded": "false" } });
    const back = !v.last && v.asset !== card.current && btn("이 버전으로 되돌리기", () => {
      dialog.close();
      env.commit([{ op: "app.restore", id: card.id, asset: v.asset }]).then(() => toast("되돌렸습니다. 실행하려면 다시 동의가 필요할 수 있습니다."));
    }, { kind: "small" });
    return h("li", { class: "dap-version" },
      h("div", { class: "dap-version-line" },
        h("span", { class: "dap-version-at" }, short(v.at)), h("span", { class: "chip" }, byWord(v.by)),
        v.last && h("span", { class: "chip accent" }, "지금 버전"),
        h("span", { class: "dap-version-size" }, sizeText(v.bytes || 0)),
        h("span", { class: "dap-version-acts" }, look, back)),
      v.note && h("p", { class: "dap-version-note" }, v.note), code);
  });
  const dialog = openDialog({
    title: `버전 기록: ${card.title}`, wide: true,
    body: [h("p", { class: "help" }, `최근 것부터 ${num(list.length)}개 (20개까지 남습니다). 되돌리면 그 버전이 맨 위에 새로 붙습니다.`),
      h("ol", { class: "dap-versions" }, rows)],
    footer: [btn("닫기", () => dialog.close())],
  });
}

function bindData(card, env) {
  const queries = (env.page?.cards || []).filter((c) => c.type === "query");
  if (!queries.length) { toast("연결할 답 카드가 없습니다. 먼저 답을 카드로 넣으세요."); return; }
  const chosen = new Set(card.data || []);
  const why = h("p", { class: "help", role: "alert" });
  const boxes = queries.map((q) => h("input", { type: "checkbox", value: q.id, checked: chosen.has(q.id), onchange: limit }));
  function limit() {
    const count = boxes.filter((b) => b.checked).length;
    for (const b of boxes) b.disabled = !b.checked && count >= MAX_DATA;
    why.textContent = count >= MAX_DATA ? `${MAX_DATA}개까지 연결할 수 있습니다.` : "";
  }
  limit();
  const ok = h("button", { type: "submit", class: "btn primary" }, "연결");
  const dialog = openDialog({
    title: `데이터 연결: ${card.title}`,
    body: [h("fieldset", { class: "dap-pick" }, h("legend", null, "앱에 넣을 답 카드"),
      queries.map((q, i) => h("label", { class: "check" }, boxes[i], h("span", null, q.title || "답")))), why,
    h("p", { class: "help" }, "앱은 표의 읽기 전용 사본을 받습니다. 가릴 값은 가리고, 행 수와 크기에 한도가 있습니다."),
    h("p", { class: "help" }, "연결을 바꾸면 실행하기 전에 다시 동의해야 합니다. 자료를 새로 고치면 앱을 처음부터 다시 열어, 앱이 기억하던 것은 사라집니다.")],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      const data = boxes.filter((b) => b.checked).map((b) => b.value);
      dialog.close();
      env.commit([{ op: "app.data", id: card.id, data }]);
    },
  });
}

function editInfo(card, env) {
  const title = h("input", { type: "text", class: "input", id: "dap-info-title", maxlength: "80", value: card.title || "", autocomplete: "off" });
  const desc = h("textarea", { class: "input", id: "dap-info-desc", rows: "3", maxlength: "300" });
  desc.value = card.description || infos.get(keyOf(env, card))?.description || "";
  const why = h("p", { class: "help", role: "alert" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "바꾸기");
  const dialog = openDialog({
    title: "이름·설명 고치기",
    body: [h("div", { class: "field" }, h("label", { for: "dap-info-title" }, "이름"), title),
      h("div", { class: "field" }, h("label", { for: "dap-info-desc" }, "설명 (선택)"), desc), why],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      if (!title.value.trim()) { why.textContent = "이름을 적어 주세요."; title.focus(); return; }
      dialog.close();
      env.commit([{ op: "app.info", id: card.id, title: title.value.trim(), description: desc.value.trim() }]);
    },
  });
}

async function newVersion(card, env) {
  const fields = await upload(card, env);
  if (fields) await env.commit([{ ...fields, id: card.id }]);
}

function askAi(card, env) {
  const ctl = asCtl(card, env);
  const field = h("textarea", { class: "input", id: "dap-ai-ask", rows: "4", maxlength: "2000", placeholder: "예: 표 머리를 고정하고, 숫자에 천 단위 쉼표를 넣어 주세요." });
  const why = h("p", { class: "help", role: "alert" });
  const result = h("div", { class: "dap-ai-result" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "고쳐 보기");
  let proposal = null;
  const dialog = openDialog({
    title: `AI에게 고치게 하기: ${card.title}`, wide: true,
    body: [h("div", { class: "field" }, h("label", { for: "dap-ai-ask" }, "무엇을 바꿀까요?"), field,
      h("p", { class: "help" }, "AI는 지금 코드와 이 요청(연결한 카드의 열 이름만)을 받습니다. 바로 적용하지 않고 먼저 보여 드립니다.")), why, result],
    footer: [btn("닫기", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      why.textContent = "";
      dialog.setError(null);
      if (proposal) {
        try {
          await env.app.api(`${ctl.a}/ai/${encodeURIComponent(proposal)}/accept`, "POST", { sha: env.page.sha });
        } catch (failure) {
          if (failure.code === "changed") { dialog.close(); toast("다른 곳에서 바뀌었습니다. 새로 불러옵니다."); await env.reload(); return; }
          dialog.setError(failure);
          return;
        }
        dialog.close();
        toast(`새 버전으로 저장했습니다. ${AGAIN_NOTE}`);
        await env.reload();
        return;
      }
      if (!field.value.trim()) { why.textContent = "무엇을 바꿀지 적어 주세요."; field.focus(); return; }
      let made, before;
      try {
        [made, before] = await Promise.all([env.app.api(`${ctl.a}/ai`, "POST", { ask: field.value.trim() }), env.app.api(`${ctl.a}?source=1`)]);
      } catch (failure) { dialog.setError(failure); return; }
      const text = unifiedDiff(before.source || "", made.source || "");
      fill(result,
        h("p", { class: "help" }, `새 코드 ${sizeText(made.bytes || 0)}${made.scan?.too_big ? ` · ${TOO_BIG}` : ""}`),
        warningsNode(made.scan),
        text ? h("div", { class: "diffblock dap-diff" }, diffView.view(text, { mode: "unified", lang: "html", key: `dap-ai-${card.id}` }))
          : h("p", { class: "help" }, "바뀐 줄이 없습니다."),
        h("p", { class: "dap-preview-label" }, "미리보기 (스크립트 꺼짐)"),
        h("div", { class: "dap-preview" }, h("iframe", { sandbox: "", src: `${ctl.a}/ai/${encodeURIComponent(made.proposal)}/preview`,
          title: "AI가 고친 앱 미리보기 (스크립트 꺼짐)", loading: "lazy", referrerpolicy: "no-referrer" })),
        h("p", { class: "help" }, AGAIN_NOTE));
      if (made.scan?.too_big) return;
      proposal = made.proposal;
      field.disabled = true;
      ok.textContent = "이 버전으로 저장";
    }),
  });
}

async function revoke(card, env) {
  const ctl = asCtl(card, env);
  try {
    await env.app.api(`${ctl.a}/consent`, "DELETE");
  } catch (failure) { toast(failure.message || "실행 허락을 거두지 못했습니다"); return; }
  const info = infos.get(ctl.key);
  if (info) infos.set(ctl.key, { ...info, consent: { run: false, data: false } });
  if (ctl.wrap) { stopFrame(ctl); ctl.state = "off"; ctl.draw(); }
  toast("이 PC의 실행 허락을 거두었습니다. 다시 실행하려면 동의가 필요합니다.");
}

// --- a new app, or a new version: paste or a file, checked (size, warnings, a dead preview), then 넣기 ---------------------

function upload(card, env) {
  const base = env.app.base();
  return new Promise((resolve) => {
    let done = false, uploaded = null;
    const finish = (value) => { if (!done) { done = true; resolve(value); } };
    const reset = () => { uploaded = null; fill(check); submit.textContent = "확인"; };
    const choice = (value, label) => h("label", null,
      h("input", { type: "radio", name: "dap-way", value, checked: value === "paste", onchange: () => { paste.hidden = value !== "paste"; file.hidden = value === "paste"; reset(); } }),
      h("span", null, label));
    const text = h("textarea", { class: "input mono", id: "dap-src", rows: "12", spellcheck: "false", "aria-label": "HTML", oninput: reset });
    const input = h("input", { type: "file", id: "dap-file", accept: ".html,.htm,text/html", onchange: reset });
    const paste = h("div", { class: "field" }, h("label", { for: "dap-src" }, "HTML"), text,
      h("p", { class: "help" }, "파일 하나에 모두 들어 있는 HTML만 실행됩니다. 밖의 파일이나 주소는 열리지 않습니다."));
    const file = h("div", { class: "field", hidden: true }, h("label", { for: "dap-file" }, "HTML 파일 (.html)"), input,
      h("p", { class: "help" }, "UTF-8 또는 CP949. 512KB까지."));
    const title = !card && h("input", { type: "text", class: "input", id: "dap-title", maxlength: "80", autocomplete: "off" });
    const desc = !card && h("input", { type: "text", class: "input", id: "dap-desc", maxlength: "300", autocomplete: "off" });
    const memo = card && h("input", { type: "text", class: "input", id: "dap-memo", maxlength: "200", autocomplete: "off",
      placeholder: "무엇이 바뀌었는지" });
    const check = h("div", { class: "dap-check", "aria-live": "polite" });
    const why = h("p", { class: "help", role: "alert" });
    const submit = h("button", { type: "submit", class: "btn primary" }, "확인");
    const fields = [
      h("div", { class: "seg", role: "radiogroup", "aria-label": "가져오는 방법" }, choice("paste", "HTML 붙여넣기"), choice("file", "파일 불러오기")),
      paste, file,
      title && h("div", { class: "field" }, h("label", { for: "dap-title" }, "이름"), title),
      desc && h("div", { class: "field" }, h("label", { for: "dap-desc" }, "설명 (선택)"), desc),
      memo && h("div", { class: "field" }, h("label", { for: "dap-memo" }, "메모 (선택)"), memo),
      h("p", { class: "help" }, "넣기 전에는 스크립트를 실행하지 않습니다. 넣은 뒤에도 실행을 눌러 동의해야 켜집니다."),
      check, why];
    const dialog = openDialog({
      title: card ? `새 버전 올리기: ${card.title}` : "웹 앱 카드", wide: true, body: fields,
      footer: [btn("취소", () => dialog.close()), submit],
      onClose: () => finish(null),
      onSubmit: () => busy(submit, async () => {
        why.textContent = "";
        dialog.setError(null);
        if (title && !title.value.trim()) { why.textContent = "이름을 적어 주세요."; title.focus(); return; }
        if (uploaded) {
          finish(card ? { op: "app.version", asset: uploaded.asset, note: memo.value.trim() }
            : { op: "app.new", asset: uploaded.asset, title: title.value.trim(), description: desc.value.trim() });
          dialog.close();
          return;
        }
        let blob;
        if (!paste.hidden) {
          if (!text.value.trim()) { why.textContent = "HTML을 붙여 넣으세요."; text.focus(); return; }
          if (utf8Bytes(text.value) > MAX) { why.textContent = TOO_BIG; return; }
          blob = new Blob([text.value], { type: "application/octet-stream" });
        } else {
          const picked = input.files[0];
          if (!picked) { why.textContent = "파일을 고르세요."; input.focus(); return; }
          if (picked.size > MAX) { why.textContent = TOO_BIG; return; }
          blob = new Blob([picked], { type: "application/octet-stream" });
        }
        let got;
        try {
          got = await env.app.api(`${base}/dash/app-assets`, "POST", blob);
        } catch (failure) { dialog.setError(failure); return; }
        if (got.scan?.too_big) { why.textContent = TOO_BIG; return; }
        uploaded = got;
        fill(check,
          h("p", { class: "help" }, `${sizeText(got.bytes || 0)} · 스크립트는 아직 실행하지 않았습니다.`),
          warningsNode(got.scan),
          h("p", { class: "dap-preview-label" }, "미리보기 (스크립트 꺼짐)"),
          h("div", { class: "dap-preview" }, h("iframe", { sandbox: "", src: `${base}/dash/app-assets/${encodeURIComponent(got.asset)}/preview`,
            title: "미리보기 (스크립트 꺼짐)", loading: "lazy", referrerpolicy: "no-referrer" })));
        submit.textContent = card ? "올리기" : "넣기";
      }),
    });
    (paste.hidden ? input : text).focus();
  });
}

// --- the registration ---------------------------------------------------------------------------------------------------

register("app", {
  label: "웹 앱", glyph: "window", titled: true, editLabel: "코드 고치기",
  body: appBody,
  edit: (card, env) => upload(card, env),
  menu(card, env) {
    if (env.editing) return [];
    const ctl = asCtl(card, env);
    return [
      { label: "코드 보기", icon: "code", onSelect: () => showCode(ctl) },
      { label: "버전 기록", icon: "history", onSelect: () => versions(card, env) },
      { label: "데이터 연결…", icon: "table", onSelect: () => bindData(card, env) },
      { label: "이름·설명 고치기", icon: "edit", onSelect: () => editInfo(card, env) },
      { label: "새 버전 올리기", icon: "up", onSelect: () => newVersion(card, env) },
      { label: "AI에게 고치게 하기", icon: "spark", onSelect: () => askAi(card, env) },
      { label: "복제", icon: "copy", onSelect: () => env.commit([{ op: "app.copy", id: card.id }]) },
      { label: "HTML로 내려받기", icon: "down", onSelect: () => downloadFrom(`${ctl.a}/file`, `${card.title || "app"}.html`) },
      { label: "실행 허락 취소", icon: "lock", disabled: !agreed(ctl), onSelect: () => revoke(card, env) },
    ];
  },
});

// --- the chat's 대시보드에 고정 for a page block ---------------------------------------------------------------------------

export function pinApp(app, cid, entryId, n, title, open) {
  const base = `${app.base()}/dash`;
  const target = h("select", { class: "input", id: "dap-pin-dash", "aria-label": "대시보드" });
  const name = h("input", { type: "text", class: "input", id: "dap-pin-name", maxlength: "80", value: title || "", autocomplete: "off",
    placeholder: "비우면 앱의 제목으로 정합니다" });
  const ok = h("button", { type: "submit", class: "btn primary", disabled: true }, "고정");
  const dialog = openDialog({
    title: "대시보드에 고정",
    body: [h("div", { class: "field" }, h("label", { for: "dap-pin-dash" }, "대시보드"), target),
      h("div", { class: "field" }, h("label", { for: "dap-pin-name" }, "카드 이름"), name),
      h("p", { class: "help" }, "대시보드에서도 처음에는 꺼져 있습니다. 실행을 눌러 동의하면 켜집니다. 한 대시보드에 앱은 6개까지입니다.")],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const to = target.value;
      try {
        const made = await app.api(`${base}/b/${encodeURIComponent(to)}/apps`, "POST", { chat: cid, entry: entryId, n, title: name.value.trim() });
        dialog.close();
        document.dispatchEvent(new CustomEvent("dash:changed", { detail: { id: to } }));
        toast(`‘${made.title}’ 앱을 대시보드에 고정했습니다`, { action: { label: "대시보드 열기", onclick: () => (app.openDash ? app.openDash(to) : open?.(to)) } });
      } catch (failure) {
        dialog.setError(failure);
      }
    }),
  });
  app.api(base).then((tree) => {
    const usable = tree.dashboards.filter((d) => d.id);
    target.replaceChildren(...usable.map((d) => h("option", { value: d.id }, d.path.replace(/\.dash\.json$/, ""))));
    ok.disabled = !usable.length;
    if (!usable.length) dialog.setError(new Error("대시보드가 없습니다. 먼저 새 대시보드를 만드세요."));
  }).catch((failure) => dialog.setError(failure));
}
