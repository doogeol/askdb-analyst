// 내 구독 관리 (design-agent §2.2, §6.7, §6.8, §8.3; docs/agent-contract.md "Phase 2"): the list, 구독 추가 with its
// 확인 숫자, and one subscription's page. What came from another PC is only ever text, drawn by the app's markdown.
import { h, icon, fill, btn, busy, callout, codeBlock, emptyState, errorCallout, num, openDialog, skeleton, switchControl,
  toast, when } from "./ui.js";
import { parse, render } from "./markdown.js";
import { check, field, group, scheduleControl, whenOf } from "./agentjobs.js";

const JOIN_MS = 5000;  // GET /api/peer/joins, only while the dialog is open
const WATCH_MS = 30000;  // after 지금 가져오기
const SAME_DIGITS = "상대 화면의 숫자와 같은지 확인하세요";
const AI_DENIED = "보낸 사람이 받는 쪽 AI로 보내는 것을 허용하지 않아 켤 수 없습니다.";
const LEVEL_WORDS = { 1: "보기", 2: "구독", 3: "제안", 4: "편집" };
const PROPOSAL_WORDS = { queued: "상대 PC에 아직 보내지 못함", waiting: "답 기다리는 중", applied: "적용됨", declined: "거절됨",
  failed: "보내지 못함" };
const NOT_SENT = "상대 PC에 아직 보내지 못함. 켜지면 보냅니다.";
const BUSY = "상대 PC에서 이 문서를 고치는 중입니다. 제안으로 보낼까요?";
const DISCARD_HINT = "닫으면 쓴 글이 사라집니다. 한 번 더 닫으면 버립니다.";
const ACTION = /^(propose|edit)-(i[0-9a-f]{16})$/;  // the last part of the address: an editor to open
const RAW_NOTE = "원본 자료는 읽기 전용입니다. 표는 앞의 200행만 보여 줍니다.";
const RAW = ["source_doc", "table"];
const AI_CONSENT = "켜면 구독한 내용의 일부가 이 PC의 AI 연결(설정에서 정한 연결)로 전송됩니다. 켜는 것은 이에 동의하는 것입니다.";

let app = null, box = null, hooks = null;
let peer = null, list = null, joins = [], failed = null;  // GET /api/peer, {base}/peer/subs, /api/peer/joins
let subId = null, detail = null;  // GET {base}/peer/subs/{sid}
let sent = [];  // GET {base}/peer/subs/{sid}/proposals
let wantAction = null;  // [, "propose"|"edit", item id] of the address, until it is opened
let edit = null;  // the settings form of the sub page, kept while it is used
let tested = null;  // what 연결 시험 said
let seq = 0, timer = null, watchUntil = 0, on = false;

export function init(given, container, given_hooks) {
  app = given;
  box = container;
  hooks = given_hooks;
}

export function reset() {
  leave();
  seq += 1;
  peer = list = failed = detail = edit = tested = null;
  joins = [];
  sent = [];
  wantAction = subId = null;
  watchUntil = 0;
  if (box) fill(box);
}

export function enter(sid, action) {
  on = true;
  if (sid !== subId) { detail = edit = tested = null; sent = []; }
  wantAction = ACTION.exec(action || "");
  subId = sid;
  paint();
  load();
}

export function leave() {
  on = false;
  clearTimeout(timer);
  timer = null;
}

const api = (path, method, body) => app.api(`${app.base()}${path}`, method, body);
const subPath = (sid) => `/peer/subs/${encodeURIComponent(sid)}`;
const stamp = (value) => (typeof value === "number" ? when(new Date(value * 1000).toISOString()) : when(value));
const goList = () => app.go("agent", app.state.id, { tab: "subs" });
const goSub = (sid) => app.go("agent", app.state.id, { tab: "subs", job: sid });

async function load() {
  if (!app.state.id) return;
  const turn = ++seq, base = app.base(), wanted = subId;
  clearTimeout(timer);
  try {
    const found = await app.api("/api/peer");
    let subs = null, asked = [], one = null, mine = [];
    if (found.available) {
      [subs, asked, one, mine] = await Promise.all([api("/peer/subs"), app.api("/api/peer/joins").then((r) => r.joins, () => []),
        wanted ? api(subPath(wanted)).catch((error) => error) : null,
        wanted ? api(`${subPath(wanted)}/proposals`).then((r) => r.proposals, () => []) : []]);
    }
    if (turn !== seq || base !== app.base()) return;
    peer = found;
    list = subs;
    joins = asked;
    detail = one;
    sent = mine;
    failed = null;
  } catch (error) {
    if (turn !== seq || base !== app.base()) return;
    failed = error;
  }
  paint();
  openWanted();
  if (on && !document.hidden && Date.now() < watchUntil) timer = setTimeout(load, JOIN_MS);
}

// The editor the address asks for, once the subscription is read.
function openWanted() {
  if (!wantAction || !on || !detail || detail instanceof Error || detail.sub.id !== subId) return;
  const [, mode, iid] = wantAction;
  wantAction = null;
  const item = detail.items.find((i) => i.id === iid);
  if (item && detail.sub.level >= (mode === "edit" ? 4 : 3)) writeDialog(detail.sub, mode, item);
}

export function paint() {
  if (!box) return;
  if (failed && !peer) {
    fill(box, errorCallout(failed, "구독을 불러오지 못했습니다."), btn("다시 보기", load, { kind: "small", attrs: { "data-key": "sb-reload" } }));
  } else if (!peer) {
    fill(box, skeleton());
  } else if (!peer.available) {
    fill(box, callout("info", h("p", { class: "message" }, peer.reason)));
  } else if (!list) {
    fill(box, failed ? errorCallout(failed) : skeleton());
  } else if (subId) {
    paintSub();
  } else {
    paintList();
  }
}

const stateLine = (sub) => [sub.state_word, sub.next_try && `다음 시도 ${stamp(sub.next_try)}`].filter(Boolean).join(" · ");

const head = (sub) => [h("span", { class: "chip" }, sub.word), h("span", { class: "small muted" }, `${sub.peer_name} · ${num(sub.items)}개`)];

async function pull(sub, button) {
  await busy(button, async () => {
    await api(`${subPath(sub.id)}/pull`, "POST");
    watchUntil = Date.now() + WATCH_MS;
    await load();
  }).catch(app.fail);
}

const pullButton = (sub, key) => btn("지금 가져오기", (e) => pull(sub, e.currentTarget), { kind: "small", glyph: "history",
  attrs: { "data-key": `${key}-pull`, "aria-label": `${sub.share_name} 지금 가져오기` } });

// --- the list ------------------------------------------------------------------------------------

function paintList() {
  const add = btn("구독 추가", () => joinDialog(), { kind: "primary", glyph: "plus", attrs: { "data-key": "sb-add" } });
  const waiting = joins.filter((j) => j.state === "waiting");
  const ready = list.joins || [];
  fill(box,
    failed && errorCallout(failed),
    ready.length > 0 && h("ul", { class: "ag-list", "aria-label": "승인된 연결" }, ready.map((join) => h("li", { class: "card pad row" },
      h("span", { class: "grow" }, `${join.peer_name}이(가) 승인했습니다. 가져올 묶음을 고르세요.`),
      btn("묶음 고르기", () => joinDialog(join), { kind: "small primary", attrs: { "data-key": `sb-take-${join.join}` } })))),
    waiting.length > 0 && h("ul", { class: "ag-list", "aria-label": "승인 기다리는 중" }, waiting.map((join) => h("li", { class: "card pad row" },
      h("span", { class: "grow" }, `${join.peer_name} · 승인 기다리는 중`),
      btn("이어서 보기", () => joinDialog(join), { kind: "small", attrs: { "data-key": `sb-wait-${join.join}` } }),
      btn("취소", (e) => busy(e.currentTarget, async () => {
        await app.api(`/api/peer/joins/${encodeURIComponent(join.join)}`, "DELETE");
        await load();
      }).catch(app.fail), { kind: "quiet small", attrs: { "data-key": `sb-unwait-${join.join}`, "aria-label": `${join.peer_name} 요청 취소` } })))),
    list.subs.length === 0 && !ready.length && !waiting.length
      ? emptyState({ glyph: "clock", title: "아직 구독한 것이 없습니다", text: "다른 PC에서 받은 초대 코드로 시작합니다.", actions: add })
      : [h("div", { class: "row" }, add), h("ul", { class: "ag-list", "aria-label": "구독 목록" }, list.subs.map((sub) => h("li", { class: "card pad ag-row" },
        h("div", { class: "ag-rowhead" }, h("button", { type: "button", class: "ag-name", "data-key": `sb-${sub.id}-open`, onclick: () => goSub(sub.id) },
          sub.share_name), head(sub)),
        h("p", { class: "small num" }, sub.last_ok ? `마지막 가져오기 ${stamp(sub.last_ok)}` : "아직 가져오지 않았습니다"),
        h("p", { class: "small" }, stateLine(sub)),
        h("div", { class: "row ag-actions" }, pullButton(sub, `sb-${sub.id}`)))))]);
}

// --- 구독 추가 -----------------------------------------------------------------------------------

// `from`: a join already made (waiting or approved); without it the dialog starts at the code.
function joinDialog(from) {
  let timeout = null, alive = true;
  const body = h("div", { class: "stack" }), foot = h("div", { class: "row" });
  const close = (label = from ? "닫기" : "취소") => btn(label, () => dialog.close(), { attrs: { "data-key": "sb-join-close" } });
  let step = null;  // the submit of the step that is shown
  const dialog = openDialog({
    title: "구독 추가", wide: true, body, footer: [foot], onSubmit: () => step?.(),
    onClose: () => {
      alive = false;
      clearTimeout(timeout);
      load();
    },
  });

  const codeStep = () => {
    const code = h("textarea", { class: "input ag-code", id: "sb-code", rows: "3", spellcheck: "false", autocomplete: "off", "data-key": "sb-code" });
    const go = h("button", { type: "submit", class: "btn primary", "data-key": "sb-join" }, "연결하기");
    fill(body, field("sb-code", "초대 코드", code, "상대가 보낸 PC1- 로 시작하는 코드를 붙여 넣으세요."));
    fill(foot, close(), go);
    code.focus();
    step = () => busy(go, async () => {
      dialog.setError(null);
      waitStep(await app.api("/api/peer/join", "POST", { code: code.value.trim() }));
    }).catch((error) => dialog.setError(error));
  };

  const who = (join) => [
    h("p", null, h("b", null, join.peer_name), join.addresses?.length ? h("span", { class: "muted small" }, ` · ${join.addresses.join(", ")}`) : null),
    h("p", { class: "ag-digits num" }, join.digits),
    h("p", { class: "help" }, SAME_DIGITS)];

  const waitStep = (join) => {
    if (!alive) return;
    step = null;
    fill(body, who(join), h("p", { role: "status" }, "승인 기다리는 중"));
    fill(foot, btn("요청 취소", (e) => busy(e.currentTarget, async () => {
      await app.api(`/api/peer/joins/${encodeURIComponent(join.join)}`, "DELETE");
      dialog.close();
    }).catch((error) => dialog.setError(error)), { attrs: { "data-key": "sb-join-cancel" } }),
    close("닫기"));  // closing keeps the request: the list shows it again
    const poll = async () => {
      let found;
      try {
        found = (await app.api("/api/peer/joins")).joins.find((j) => j.join === join.join);
      } catch (error) {
        if (!alive) return;
        dialog.setError(error);
        timeout = setTimeout(poll, JOIN_MS);
        return;
      }
      if (!alive) return;
      dialog.setError(null);
      if (found?.state === "approved") pickStep({ ...join, ...found });
      else if (found?.state === "waiting") timeout = setTimeout(poll, JOIN_MS);
      else {
        fill(body, who(join), callout("warn", h("p", { class: "message" },
          found?.state === "refused" ? "상대가 거절했습니다." : "연결 요청이 끝났습니다. 새 초대 코드를 받으세요.")));
        fill(foot, close());
      }
    };
    timeout = setTimeout(poll, JOIN_MS);
  };

  const pickStep = (join) => {
    const shares = join.shares || [];
    const chosen = new Set(shares.map((s) => s.share || s.id));
    const v = { every: "24h", at: "07:00", day: 0, hours: 3, limit: false, since: "07:00", until: "22:00", catch_up: true };
    const denied = () => shares.some((s) => chosen.has(s.share || s.id) && (s.ai === "deny" || s.ai_allowed === false));
    const consent = h("p", { class: "help", hidden: true }, AI_CONSENT);
    const why = h("p", { class: "help", hidden: true }, AI_DENIED);
    const sync = () => { consent.hidden = !(search.checked || toAi.checked); };
    const search = switchControl({ label: "내 검색에 포함", key: "sb-search", onchange: sync });
    const toAi = switchControl({ label: "내 AI로 보내기", key: "sb-toai", onchange: sync });
    const gate = () => {
      const no = denied();
      search.disabled = toAi.disabled = no;
      if (no) { search.checked = false; toAi.checked = false; }
      why.hidden = !no;
      sync();
    };
    const take = h("button", { type: "submit", class: "btn primary", "data-key": "sb-take" }, "구독하기");
    fill(body,
      h("p", null, `${join.peer_name}이(가) 승인했습니다.`),
      shares.length
        ? group("가져올 묶음 (지금 프로젝트로)", shares.map((s) => {
          const id = s.share || s.id;
          return check(`sb-share-${id}`, `${s.name}${s.word ? ` · ${s.word}` : ""}`, true, (yes) => {
            if (yes) chosen.add(id);
            else chosen.delete(id);
            gate();
          });
        }))
        : h("p", { class: "help" }, "아직 공유받은 묶음이 없습니다."),
      group("언제", scheduleControl(v, "sb-new")),
      h("div", { class: "stack" }, search, toAi, consent, why));
    fill(foot, close(), shares.length > 0 && take);
    gate();
    step = () => busy(take, async () => {
      if (!chosen.size) throw new Error("가져올 묶음을 하나 이상 고르세요.");
      for (const id of chosen) {
        const made = await api("/peer/subs", "POST", { join: join.join, share: id, when: whenOf(v), in_search: false, to_ai: false });
        // Turning either on names the consent it was given under (§8.3).
        if (search.checked || toAi.checked) {
          await api(subPath(made.sub.id), "PATCH", { in_search: search.checked, to_ai: toAi.checked, consent: peer.consent.version });
        }
        chosen.delete(id);
      }
      hooks.changed();
      dialog.close();
    }).catch((error) => dialog.setError(error));
  };

  if (!from) codeStep();
  else if (from.state === "approved") pickStep(from);
  else waitStep(from);
}

// --- one subscription ----------------------------------------------------------------------------

function paintSub() {
  const back = btn("구독 목록", goList, { kind: "quiet small ag-back", glyph: "left", attrs: { "data-key": "sb-back" } });
  if (detail instanceof Error) {
    fill(box, back, errorCallout(detail, "구독을 불러오지 못했습니다."));
    return;
  }
  if (!detail || detail.sub.id !== subId) {
    fill(box, back, skeleton());
    return;
  }
  const { sub, items, outbox } = detail;
  fill(box, back, failed && errorCallout(failed),
    h("div", { class: "ag-rowhead" }, h("h2", { class: "ag-title" }, sub.share_name), head(sub)),
    h("p", { class: "small num" }, sub.last_ok ? `마지막 가져오기 ${stamp(sub.last_ok)}` : "아직 가져오지 않았습니다"),
    h("p", { class: "small", role: "status" }, stateLine(sub)),
    h("div", { class: "row ag-actions" }, pullButton(sub, "sb-page"),
      btn("연결 시험", (e) => test(sub, e.currentTarget), { kind: "small", attrs: { "data-key": "sb-test" } }),
      btn("새 주소 코드 넣기", () => addressDialog(sub), { kind: "small", attrs: { "data-key": "sb-address" } }),
      btn("구독 끊기", () => endDialog(sub), { kind: "danger small", attrs: { "data-key": "sb-end" } })),
    tested?.id === sub.id && callout(tested.ok ? "good" : "warn", [h("p", { class: "message" }, tested.text),
      h("p", { class: "help" }, `단계: ${tested.stage}`)]),
    h("section", { class: "card pad stack" }, h("h3", { class: "section-title" }, "가져온 것"),
      items.length ? tree(sub, items) : h("p", { class: "help" }, "아직 가져온 것이 없습니다.")),
    (sub.level >= 3 || sent.length > 0) && sentCard(sub),
    h("section", { class: "card pad stack" }, h("h3", { class: "section-title" }, "대기 중인 전송"),
      outbox.length ? h("ul", { class: "ag-list" }, outbox.map((entry) => h("li", { class: "row ag-actions" },
        h("span", { class: "grow small" }, entry.title || entry.kind || entry.action || "전송"),
        h("span", { class: "small muted" }, [entry.state_word || entry.state, entry.next_try && `다음 시도 ${stamp(entry.next_try)}`].filter(Boolean).join(" · ")))))
        : h("p", { class: "help" }, "대기 중인 전송이 없습니다.")),
    settingsCard(sub));
}

// The copy as a read-only tree, built from the display paths; nothing here is a path of this PC.
function tree(sub, items) {
  const rootNode = { folders: new Map(), files: [] };
  for (const item of items) {
    const parts = String(item.path || item.title).split("/").filter(Boolean);
    let at = rootNode;
    for (const part of parts.slice(0, -1)) {
      if (!at.folders.has(part)) at.folders.set(part, { folders: new Map(), files: [] });
      at = at.folders.get(part);
    }
    at.files.push(item);
  }
  const level = (node) => h("ul", { class: "ag-tree" },
    [...node.folders].map(([name, child]) => h("li", null, h("details", { open: true }, h("summary", null, name), level(child)))),
    node.files.map((item) => h("li", null, btn(item.title, () => openItem(sub, item), { kind: "quiet small ag-start",
      glyph: item.kind === "report" || item.kind === "table" ? "diff" : null, attrs: { "data-key": `sb-item-${item.id}` } }))));
  return level(rootNode);
}

const FRONT_MATTER = /^---\r?\n[\s\S]*?\r?\n---\r?\n/;

// The app's markdown: no HTML is read, a link asks before it opens, a picture stays a word (nothing is loaded).
function markdown(text) {
  const table = (align, headRow, rows) => h("div", { class: "tablewrap" }, h("table", null,
    h("thead", null, h("tr", null, headRow.map((cell) => h("th", null, cell)))),
    h("tbody", null, rows.map((row) => h("tr", null, row.map((cell) => h("td", null, cell)))))));
  const code = (source, options) => codeBlock(source, { lang: options?.lang || "" });
  try {
    return render(parse(String(text).replace(FRONT_MATTER, ""), { wiki: true }),
      { codeBlock: code, htmlPreview: (source) => code(source), deck: (source) => code(source), table, openExternal: app.openExternal });
  } catch (error) {
    console.error(error);
    return [h("p", { class: "md-pre" }, String(text))];
  }
}

// One item of a copy, read-only; also opened from the 구독 section of the wiki tree (wikitree.js).
export function openItem(sub, item) {
  const holder = h("div", { class: "md ag-mdview" }, skeleton());
  const go = (mode) => () => {
    dialog.close();
    app.go("agent", app.state.id, { tab: "subs", job: sub.id, sub: `${mode}-${item.id}` });
  };
  const note = item.kind === "note";
  const dialog = openDialog({ title: item.title, wide: true,
    body: h("div", { class: "stack" }, h("p", null, h("span", { class: "chip" }, sub.word || LEVEL_WORDS[sub.level])),
      RAW.includes(item.kind) && h("p", { class: "help" }, RAW_NOTE), holder),
    footer: [btn("닫기", () => dialog.close(), { attrs: { autofocus: true } }),
      note && sub.level >= 3 && btn("제안 보내기", go("propose"), { attrs: { "data-key": "sb-item-propose" } }),
      note && sub.level >= 4 && btn("편집", go("edit"), { kind: "primary", attrs: { "data-key": "sb-item-edit" } })] });
  api(`${subPath(sub.id)}/items/${encodeURIComponent(item.id)}`).then((reply) => fill(holder,
    reply.kind === "source_doc" ? h("pre", { class: "code wrap ag-sample", tabindex: "0" }, reply.text) : markdown(reply.text)),
  (error) => fill(holder, errorCallout(error)));
}

// --- 제안, 편집 ------------------------------------------------------------------------------------

function sentCard(sub) {
  return h("section", { class: "card pad stack" }, h("h3", { class: "section-title" }, "보낸 제안과 그 결과"),
    sub.level >= 3 && h("div", { class: "row" }, btn("새 노트 제안", () => writeDialog(sub, "new"), { kind: "small", glyph: "plus",
      attrs: { "data-key": "sb-new-note" } })),
    sent.length ? h("ul", { class: "ag-list" }, sent.map((p) => h("li", { class: "stack" },
      h("div", { class: "ag-rowhead" }, h("b", null, p.title), h("span", { class: "chip" }, p.state_word || PROPOSAL_WORDS[p.state] || p.state),
        h("span", { class: "small muted num" }, stamp(p.at))),
      p.message && h("p", { class: "small" }, p.message),
      p.reason && h("p", { class: "small" }, `이유: ${p.reason}`),
      p.state === "failed" && h("div", { class: "row ag-actions" }, failedButtons(sub, p.oid, p.title)))))
      : h("p", { class: "help" }, "아직 보낸 제안이 없습니다."));
}

function failedButtons(sub, oid, title) {
  if (!oid) return null;
  const path = `${subPath(sub.id)}/outbox/${encodeURIComponent(oid)}`;
  const act = (work) => (e) => busy(e.currentTarget, async () => {
    await work();
    hooks.changed();
    await load();
  }).catch(app.fail);
  return [btn("다시 보내기", act(() => api(`${path}/retry`, "POST")), { kind: "small", attrs: { "data-key": `sb-retry-${oid}`, "aria-label": `${title} 다시 보내기` } }),
    btn("버리기", act(() => api(path, "DELETE")), { kind: "quiet small", attrs: { "data-key": `sb-drop-${oid}`, "aria-label": `${title} 버리기` } })];
}

// mode "new": a new note; "propose": a change of `item` as a proposal; "edit": the item itself (level 4).
// The editor is its own text box; the copy of the other PC is never written here.
function writeDialog(sub, mode, item = null) {
  const title = h("input", { type: "text", class: "input", id: "sb-w-title", maxlength: "120", autocomplete: "off", "data-key": "sb-w-title" });
  const text = h("textarea", { class: "input ag-write", id: "sb-w-text", rows: "14", "data-key": "sb-w-text", disabled: mode !== "new" });
  const message = h("input", { type: "text", class: "input", id: "sb-w-message", maxlength: "500", autocomplete: "off", "data-key": "sb-w-message" });
  const body = h("div", { class: "stack" }), foot = h("div", { class: "row" });
  const save = h("button", { type: "submit", class: "btn primary", "data-key": "sb-w-send", disabled: mode !== "new" },
    mode === "edit" ? "저장" : "제안 보내기");
  let base = "", first = "", warned = false, step = null;
  const dirty = () => text.value !== first || !!title.value.trim() || !!message.value.trim();
  const dialog = openDialog({
    title: mode === "new" ? "새 노트 제안" : `${mode === "edit" ? "편집" : "제안 보내기"} · ${item.title}`, wide: true, body, footer: [foot],
    onSubmit: () => step?.(),
    guard: () => {
      if (!dirty() || warned) return true;
      warned = true;
      dialog.setError(new Error(DISCARD_HINT));
      return false;
    },
  });
  const close = (label = "취소") => btn(label, () => dialog.close(), { attrs: { "data-key": "sb-w-close" } });
  const done = async (words) => {
    dialog.close();
    toast(words);
    hooks.changed();
    await load();
  };
  const pull = () => api(`${subPath(sub.id)}/pull`, "POST").catch(() => {});  // the copy takes what is there now
  const propose = async () => {
    const reply = await api(`${subPath(sub.id)}/proposals`, "POST", { ...(item ? { item: item.id } : { title: title.value.trim() }),
      text: text.value, message: message.value.trim() });
    await done(reply.sent ? "제안을 보냈습니다." : NOT_SENT);
  };

  const put = async () => {
    const reply = await api(`${subPath(sub.id)}/items/${encodeURIComponent(item.id)}`, "PUT", { text: text.value, base_sha: base });
    if (reply.state === "conflict") conflictStep(reply.theirs);
    else if (reply.state === "busy") busyStep();
    else if (reply.state === "saved") { await pull(); await done("저장했습니다."); }
    else await done(reply.state === "rate" && reply.sent ? "제안으로 보냈습니다." : NOT_SENT);
  };

  const run = (button, work) => busy(button, async () => {
    dialog.setError(null);
    await work();
  }).catch((error) => dialog.setError(error));

  const writeStep = (notice) => {
    fill(body, notice, mode === "new" && field("sb-w-title", "제목", title), field("sb-w-text", "글", text),
      mode !== "edit" && field("sb-w-message", "전할 말(선택)", message));
    fill(foot, close(), save);
    step = () => run(save, () => {
      if (mode === "new" && !title.value.trim()) throw new Error("제목을 적으세요.");
      return mode === "edit" ? put() : propose();
    });
  };

  // Both texts side by side; nothing is merged.
  const conflictStep = (theirs) => {
    const column = (label, value) => h("div", { class: "stack" }, h("h3", null, label), h("pre", { class: "code wrap ag-sample", tabindex: "0" }, value));
    const again = h("button", { type: "submit", class: "btn primary", "data-key": "sb-w-again" }, "내 글로 다시 보내기");
    fill(body, callout("warn", h("p", { class: "message" }, "상대 PC에서 그 사이 글이 바뀌었습니다. 아무것도 합치지 않았습니다.")),
      h("div", { class: "ag-two" }, column("내 글", text.value), column("상대 PC의 지금 글", theirs.text.replace(FRONT_MATTER, ""))));
    fill(foot, close("닫기"), btn("상대 글 받기", (e) => run(e.currentTarget, async () => {
      await pull();
      await done("상대 글을 받습니다.");
    }), { attrs: { "data-key": "sb-w-theirs" } }), again);
    step = () => run(again, () => {
      base = theirs.sha;
      return put();
    });
  };

  const busyStep = () => writeStep(callout("warn", [h("p", { class: "message" }, BUSY),
    h("div", { class: "row" }, btn("제안으로 보내기", (e) => run(e.currentTarget, propose), { kind: "small", attrs: { "data-key": "sb-w-as-proposal" } }))]));

  writeStep();
  if (mode === "new") return;
  api(`${subPath(sub.id)}/items/${encodeURIComponent(item.id)}`).then((reply) => {
    const waiting = mode === "edit" ? reply.pending : null;  // my edit that has not arrived: go on from it
    first = waiting?.text ?? reply.text.replace(FRONT_MATTER, "");  // the other PC refuses a front-matter block
    text.value = first;
    base = waiting?.base_sha || reply.sha || "";
    text.disabled = save.disabled = false;
    if (mode === "edit" && !base) {
      save.disabled = true;
      dialog.setError(new Error("이 글의 판을 알 수 없어 바로 저장할 수 없습니다. 제안으로 보내 주세요."));
    }
  }, (error) => dialog.setError(error));
}

async function test(sub, button) {
  await busy(button, async () => {
    tested = { id: sub.id, ...await api(`${subPath(sub.id)}/test`, "POST") };
    paint();
  }).catch(app.fail);
}

function addressDialog(sub) {
  const code = h("textarea", { class: "input ag-code", id: "sb-addr", rows: "3", spellcheck: "false", autocomplete: "off", "data-key": "sb-addr" });
  const save = h("button", { type: "submit", class: "btn primary" }, "넣기");
  const dialog = openDialog({ title: "새 주소 코드 넣기", body: field("sb-addr", "새 주소 코드", code, "상대가 보낸 PA1- 로 시작하는 코드를 붙여 넣으세요."),
    footer: [btn("취소", () => dialog.close()), save],
    onSubmit: () => busy(save, async () => {
      await api(`${subPath(sub.id)}/address`, "POST", { code: code.value.trim() });
      dialog.close();
      await load();
    }).catch((error) => dialog.setError(error)) });
}

function endDialog(sub) {
  const end = (keep, button) => busy(button, async () => {
    await api(`${subPath(sub.id)}?keep=${keep}`, "DELETE");
    dialog.close();
    hooks.changed();
    goList();
  }).catch((error) => dialog.setError(error));
  const dialog = openDialog({ title: "구독 끊기",
    body: h("p", null, `‘${sub.share_name}’ 구독을 끊습니다. 이 PC에 가져온 사본을 남길까요?`),
    footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }),
      btn("사본 남기고 끊기", (e) => end(1, e.currentTarget), { attrs: { "data-key": "sb-end-keep" } }),
      btn("사본도 지우고 끊기", (e) => end(0, e.currentTarget), { kind: "danger", attrs: { "data-key": "sb-end-drop" } })] });
}

// 언제 and the two switches of §8.3.
function settingsCard(sub) {
  if (!edit || edit.id !== sub.id) {
    const at = sub.when || {};
    const v = { every: at.every || "off", at: at.at || "07:00", day: at.day ?? 0, hours: at.hours ?? 3, limit: !!at.window,
      since: at.window?.from || "07:00", until: at.window?.to || "22:00", catch_up: at.catch_up ?? true };
    const blocked = sub.ai_allowed === false;
    const consent = h("p", { class: "help", hidden: !(sub.in_search || sub.to_ai) }, AI_CONSENT);
    const sync = () => { consent.hidden = !(search.checked || toAi.checked); };
    const search = switchControl({ label: "내 검색에 포함", checked: sub.in_search, key: "sb-set-search", disabled: blocked, onchange: sync });
    const toAi = switchControl({ label: "내 AI로 보내기", checked: sub.to_ai, key: "sb-set-toai", disabled: blocked, onchange: sync });
    const save = h("button", { type: "submit", class: "btn primary", "data-key": "sb-set-save" }, "저장");
    const node = h("form", { class: "card pad stack", novalidate: true, onsubmit: (e) => {
      e.preventDefault();
      busy(save, async () => {
        const body = { when: whenOf(v), in_search: search.checked, to_ai: toAi.checked };
        if (body.in_search || body.to_ai) body.consent = peer.consent.version;
        await api(subPath(sub.id), "PATCH", body);
        edit = null;
        hooks.changed();
        await load();
      }).catch(app.fail);
    } }, h("h3", { class: "section-title" }, "설정"), group("언제", scheduleControl(v, "sb-set")), search, toAi, consent,
    blocked && h("p", { class: "help" }, AI_DENIED), h("div", { class: "row" }, save));
    edit = { id: sub.id, node };
  }
  return edit.node;
}
