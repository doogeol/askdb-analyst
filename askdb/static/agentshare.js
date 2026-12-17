// 나의 작업 공유하기 (design-agent §2.3, §5.1, §6.3, §8; docs/agent-contract.md "Phase 2"): consent, the listener,
// 공유 묶음, the paired PCs and their grants, 초대 코드, 승인 대기, 기록, 새 주소 코드. Everything the server or
// another PC says is put on the page as text.
import { h, icon, fill, btn, busy, bytes, callout, confirmDialog, copyText, errorCallout, num, openDialog, skeleton,
  switchControl, when } from "./ui.js";
import { field, group, check } from "./agentjobs.js";
import * as inbox from "./agentinbox.js";

const POLL_MS = 10000;  // only while this tab is on screen and the listener is on: a request to join may come any time
const INVITE_HOURS = [[1, "1시간"], [24, "1일"], [168, "7일"]];
const DEFAULT_EXPIRY = "7d";
const ITEM_KINDS = [["wiki_folder", "위키 폴더", "wiki_folders"], ["wiki_note", "위키 노트", "wiki_notes"], ["report", "보고서", "reports"],
  ["dashboard", "대시보드", "dashboards"], ["dash_folder", "대시보드 폴더", "dash_folders"]];
const NO_DASH = "대시보드 공유는 대시보드 기능이 합쳐진 뒤에 쓸 수 있습니다";
const HONEST = "보기 단계에서도 상대가 화면에 보이는 내용을 따라 적는 것은 막을 수 없고, 구독으로 가져간 사본은 되찾을 수 없습니다.";
const HIDDEN_LIMIT = "모양을 알 수 없는 비밀값과 그림 속 내용은 가릴 수 없습니다";
const SEND_ONLY = "받을 사람에게만 보내세요.";
const SAME_DIGITS = "상대 화면의 숫자와 같은지 전화나 메신저로 확인하세요";
const ACTIONS = { "pair.request": "연결 요청", "pair.approve": "연결 승인", "grant.set": "권한 설정", "grant.revoke": "권한 거두기",
  "read.manifest": "목록 읽음", "read.item": "내용 읽음", "proposal.new": "제안 받음", "proposal.apply": "제안 적용", write: "직접 고침",
  undo: "되돌림", refused: "거절함", "raw.add": "원본 자료 넣음", "raw.remove": "원본 자료 뺌", "raw.refresh": "표 다시 만듦" };
const COPIED = "이 파일들의 글이 상대 PC에 복사됩니다. 되돌릴 수 없습니다.";
const RAW_HELP = "원본 자료는 기본으로 꺼져 있습니다. 결과만 공유하는 편이 안전합니다. 넣기 전에 보낼 목록을 보여 줍니다.";
const RAW_KINDS = { source_docs: "문서 글", table_snapshot: "표" };

let app = null, box = null, hooks = null;
let peer = null, shares = null, audit = null, failed = null;  // GET /api/peer, {base}/peer/shares, {base}/peer/audit
let auditPeer = "";
let invite = null, addressCode = null;  // the codes made on this visit; never kept or put in an address
let grantPick = new Map();  // "peer share" -> {level, expires} chosen and not yet applied
let pendingPick = new Map();  // pending id -> {levels: Map(share -> level), expires}
const rawOpen = new Set(), rawOptions = new Map();  // 묶음 ids whose 원본 자료 block is open, what may go into each
let received = null;  // agentinbox.load: what came from other PCs
let wanted = "";  // the id of the card an entry of 확인할 것 points at
let seq = 0, timer = null, shown = "", on = false;

export function init(given, container, given_hooks) {
  app = given;
  box = container;
  hooks = given_hooks;
  inbox.init(app, { changed: () => { hooks.changed(); shown = ""; load(); }, audit: () => reveal("sh-audit-card") });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && on && app.state.view === "agent") load(); });
}

export function reset() {
  leave();
  seq += 1;
  peer = shares = audit = failed = invite = addressCode = received = null;
  auditPeer = shown = wanted = "";
  grantPick = new Map();
  pendingPick = new Map();
  rawOpen.clear();
  rawOptions.clear();
  if (box) fill(box);
}

export function enter() {
  on = true;
  shown = "";
  paint();
  load();
}

// Scrolls to a card, now or once it is drawn.
export function reveal(id) {
  wanted = id;
  showWanted();
}

function showWanted() {
  const node = wanted && box && !box.hidden ? document.getElementById(wanted) : null;
  if (!node) return;
  wanted = "";
  node.scrollIntoView({ block: "start" });
}

export function leave() {
  on = false;
  clearTimeout(timer);
  timer = null;
  invite = addressCode = null;
}

const api = (path, method, body) => app.api(`${app.base()}${path}`, method, body);
const stamp = (value) => (typeof value === "number" ? when(new Date(value * 1000).toISOString()) : when(value));
const sharePath = (sid) => `/peer/shares/${encodeURIComponent(sid)}`;
const peerPath = (pid) => `/api/peer/peers/${encodeURIComponent(pid)}`;
const levelWord = (n) => shares?.levels.find((l) => l.n === n)?.word || String(n);

async function load() {
  if (!app.state.id) return;
  const turn = ++seq, base = app.base();
  clearTimeout(timer);
  try {
    const found = await app.api("/api/peer");
    const [book, lines, got] = found.available && found.consent.current
      ? await Promise.all([api("/peer/shares"), api(`/peer/audit${auditPeer ? `?peer=${encodeURIComponent(auditPeer)}` : ""}`), inbox.load()])
      : [null, null, null];
    if (turn !== seq || base !== app.base()) return;
    peer = found;
    shares = book;
    audit = lines;
    received = got;
    failed = null;
  } catch (error) {
    if (turn !== seq || base !== app.base()) return;
    failed = error;
  }
  paintChanged();
  if (on && !document.hidden && peer?.listener?.on) timer = setTimeout(load, POLL_MS);
}

// The poll repaints only when an answer changed, so that nothing typed is lost under the person's hands.
function paintChanged() {
  const now = JSON.stringify([peer, shares, audit, received, failed?.message]);
  if (now === shown) return;
  shown = now;
  paint();
  showWanted();
}

// Sends, takes the new state of /api/peer when the answer has it, reads everything again.
async function send(button, work) {
  await busy(button, async () => {
    await work();
    hooks.changed();
    shown = "";
    await load();
  }).catch(app.fail);
}

export function paint() {
  if (!box) return;
  if (failed && !peer) {
    fill(box, errorCallout(failed, "공유 설정을 불러오지 못했습니다."), btn("다시 보기", load, { kind: "small", attrs: { "data-key": "sh-reload" } }));
  } else if (!peer) {
    fill(box, skeleton());
  } else if (!peer.available) {
    fill(box, callout("info", h("p", { class: "message" }, peer.reason)));
  } else if (!peer.consent.current) {
    fill(box, failed && errorCallout(failed), consentCard());
  } else if (!shares) {
    fill(box, failed ? errorCallout(failed) : skeleton());
  } else {
    fill(box, failed && errorCallout(failed), listenerCard(), pendingCard(), inbox.cards(received), sharesCard(), peopleCard(), inviteCard(),
      auditCard(), addressCard());
  }
}

const card = (title, ...children) => h("section", { class: "card pad stack ag-card" }, h("h2", { class: "section-title" }, title), ...children);

// --- first use -----------------------------------------------------------------------------------

function consentCard() {
  const agree = btn("이해했습니다, 계속", (e) => send(e.currentTarget, () => app.api("/api/peer", "PUT", { consent: peer.consent.version })),
    { kind: "primary", attrs: { "data-key": "sh-agree" } });
  return card("처음 쓰기 전에 읽어 주세요",
    callout("warn", peer.consent.text.map((line) => h("p", null, line))),
    h("div", { class: "row" }, agree));
}

// --- the listener --------------------------------------------------------------------------------

function listenerCard() {
  const at = peer.listener;
  const onoff = switchControl({ label: "공유 켜기", checked: at.on, key: "sh-on", onchange: async (value) => {
    peer = await app.api("/api/peer", "PUT", { on: value });
    hooks.changed();
    shown = "";
    await load();
  } });
  const chosen = at.candidates.some((c) => c.address === at.address);
  const address = h("select", { class: "input", id: "sh-address", "data-key": "sh-address" },
    !chosen && h("option", { value: at.address || "", selected: true }, at.address || "주소를 고르세요"),
    at.candidates.map((c) => h("option", { value: c.address, selected: c.address === at.address }, `${c.address} · ${c.label}`)));
  const port = h("input", { type: "number", class: "input", id: "sh-port", min: "1", max: "65535", step: "1", value: String(at.port),
    "data-key": "sh-port" });
  const name = h("input", { type: "text", class: "input", id: "sh-name", maxlength: "80", value: peer.me.name || "", "data-key": "sh-name" });
  const save = btn("저장", (e) => send(e.currentTarget, () => app.api("/api/peer", "PUT",
    { address: address.value || null, port: Number(port.value), name: name.value.trim() })), { kind: "small", attrs: { "data-key": "sh-save" } });
  return card("공유", onoff,
    h("div", { class: "row ag-inline" }, field("sh-address", "같은 네트워크의 다른 PC가 접속할 주소", address), h("div", { class: "ag-port" }, field("sh-port", "포트", port)),
      field("sh-name", "이 PC의 이름", name), save),
    h("p", { class: "row", role: "status" }, h("span", { class: "small" }, "연결 상태"),
      h("span", { class: `chip ${at.running ? "good" : at.on ? "crit" : ""}`.trim() }, at.running ? "실행 중" : at.on ? "실행되지 않음" : "꺼짐")),
    at.error && callout("crit", h("p", { class: "message" }, at.error)),
    at.firewall && h("div", { class: "row ag-firewall" }, h("p", { class: "help grow ag-code" }, at.firewall),
      btn("복사", (e) => copyText(at.firewall, e.currentTarget.previousElementSibling), { kind: "quiet small", glyph: "copy",
        attrs: { "data-key": "sh-firewall-copy", "aria-label": "방화벽 안내 복사" } })));
}

// --- 승인 대기 -----------------------------------------------------------------------------------

const epochOf = (choice) => {
  const found = /^(\d+)([hd])$/.exec(choice);
  return found ? Math.floor(Date.now() / 1000) + Number(found[1]) * (found[2] === "h" ? 3600 : 86400) : null;
};

const firstExpiry = () => (shares.expiry.some((e) => e.id === DEFAULT_EXPIRY) ? DEFAULT_EXPIRY : shares.expiry[0]?.id || "none");

function levelSelect(value, key, label, onchange) {
  return h("select", { class: "input", "data-key": key, "aria-label": label, onchange: (e) => onchange(Number(e.target.value)) },
    shares.levels.map((l) => h("option", { value: String(l.n), selected: l.n === value }, l.word)));
}

function expirySelect(value, key, label, onchange, id) {
  return h("select", { class: "input", id, "data-key": key, "aria-label": label, onchange: (e) => onchange(e.target.value) },
    shares.expiry.map((e) => h("option", { value: e.id, selected: e.id === value }, e.label)));
}

const honest = () => h("p", { class: "help" }, HONEST);

function pendingCard() {
  if (!peer.pending.length) return null;
  const node = card("승인 대기", h("ul", { class: "ag-list" }, peer.pending.map((p) => {
    let pick = pendingPick.get(p.id);
    if (!pick) pendingPick.set(p.id, pick = { levels: new Map(), expires: firstExpiry() });
    return h("li", { class: "stack ag-pending" },
      h("p", null, h("b", null, p.name), h("span", { class: "muted small num" }, ` · ${p.address} · ${stamp(p.at)}`)),
      h("p", { class: "ag-digits num" }, p.digits),
      h("p", { class: "help" }, SAME_DIGITS),
      shares.shares.length
        ? group("공유할 묶음과 단계", shares.shares.map((s) => h("div", { class: "row ag-grant" }, h("span", { class: "grow" }, s.name),
          levelSelect(pick.levels.get(s.id) || 0, `sh-pend-${p.id}-${s.id}`, `${s.name} 단계`, (n) => pick.levels.set(s.id, n)))),
        field(`sh-pend-exp-${p.id}`, "기한", expirySelect(pick.expires, `sh-pend-exp-${p.id}`, "기한", (v) => { pick.expires = v; }, `sh-pend-exp-${p.id}`)),
        honest())
        : h("p", { class: "help" }, "먼저 공유 묶음을 만드세요."),
      h("div", { class: "row ag-actions" },
        btn("승인", (e) => approve(p, pick, e.currentTarget), { kind: "small primary", attrs: { "data-key": `sh-approve-${p.id}`, "aria-label": `${p.name} 승인` } }),
        btn("거절", (e) => send(e.currentTarget, () => app.api(`/api/peer/pending/${encodeURIComponent(p.id)}/refuse`, "POST")),
          { kind: "small", attrs: { "data-key": `sh-refuse-${p.id}`, "aria-label": `${p.name} 거절` } })));
  })));
  node.id = "sh-pending-card";
  return node;
}

async function approve(p, pick, button) {
  const chosen = [...pick.levels].filter(([, level]) => level > 0);
  if (!chosen.length) {
    app.fail(new Error("공유할 묶음과 단계를 하나 이상 고르세요."));
    return;
  }
  for (const [sid] of chosen) {
    if (!(await firstGrantSeen(sid))) return;
  }
  const expires = epochOf(pick.expires);
  await send(button, async () => {
    await app.api(`/api/peer/pending/${encodeURIComponent(p.id)}/approve`, "POST",
      { project: app.state.id, grants: chosen.map(([share, level]) => ({ share, level, expires })) });
    pendingPick.delete(p.id);
  });
}

// --- 공유 묶음 -----------------------------------------------------------------------------------

const asPick = (entry) => (typeof entry === "string" ? { ref: entry, title: entry } : { ref: entry.ref, title: entry.title || entry.ref });

function sharesCard() {
  return card("공유 묶음",
    h("div", { class: "row" }, btn("새 묶음", () => shareDialog(null), { kind: "small primary", glyph: "plus", attrs: { "data-key": "sh-new" } })),
    !shares.shares.length && h("p", { class: "help" }, "아직 만든 묶음이 없습니다."),
    h("ul", { class: "ag-list" }, shares.shares.map((s) => h("li", { class: "stack ag-share" },
      h("div", { class: "ag-rowhead" }, h("b", null, s.name), h("span", { class: "chip" }, `${num(s.items.length)}개`),
        h("span", { class: "chip" }, s.ai === "allow" ? "AI 전송 허용" : "AI 전송 안 됨"), s.hide_sources && h("span", { class: "chip" }, "근거 이름 숨김")),
      h("p", { class: "small muted" }, s.items.map((item, i) => [i ? ", " : "", item.title || item.ref, item.ok === false && " (찾을 수 없음)"])),
      rawBlock(s),
      h("div", { class: "row ag-actions" },
        btn("미리보기", () => previewDialog(s.id), { kind: "quiet small", attrs: { "data-key": `sh-prev-${s.id}`, "aria-label": `${s.name} 미리보기` } }),
        btn("수정", () => shareDialog(s), { kind: "small", attrs: { "data-key": `sh-edit-${s.id}`, "aria-label": `${s.name} 수정` } }),
        btn("삭제", (e) => removeShare(s, e.currentTarget), { kind: "danger small", glyph: "trash", attrs: { "data-key": `sh-del-${s.id}`, "aria-label": `${s.name} 삭제` } }))))));
}

async function removeShare(s, button) {
  if (!(await confirmDialog({ title: "묶음 삭제", text: `‘${s.name}’ 묶음을 삭제할까요? 이 묶음에 준 권한도 끝납니다.`, ok: "삭제", danger: true }))) return;
  await send(button, () => api(sharePath(s.id), "DELETE"));
}

function shareDialog(share) {
  const v = { name: share?.name || "", items: new Map((share?.items || []).map((i) => [`${i.kind} ${i.ref}`, { kind: i.kind, ref: i.ref }])),
    ai: share?.ai || "deny", hide_sources: !!share?.hide_sources };
  const nameInput = h("input", { type: "text", class: "input", id: "sh-share-name", maxlength: "80", value: v.name, autocomplete: "off",
    "data-key": "sh-share-name", oninput: (e) => { v.name = e.target.value; } });
  const groups = ITEM_KINDS.map(([kind, label, listName]) => {
    const entries = (shares.pick[listName] || []).map(asPick);
    if (!entries.length) return null;
    return group(label, h("div", { class: "ag-checks" }, entries.map((entry) => {
      const key = `${kind} ${entry.ref}`;
      return check(`sh-item-${key}`, entry.title, v.items.has(key), (yes) => {
        if (yes) v.items.set(key, { kind, ref: entry.ref });
        else v.items.delete(key);
      });
    })));
  });
  const noDash = !(shares.pick.dashboards?.length || shares.pick.dash_folders?.length);
  const radio = (value, label) => h("label", { class: "check" }, h("input", { type: "radio", name: "sh-ai", value, checked: v.ai === value,
    "data-key": `sh-ai-${value}`, onchange: () => { v.ai = value; } }), h("span", null, label));
  const save = h("button", { type: "submit", class: "btn primary", "data-key": "sh-share-save" }, "저장");
  const dialog = openDialog({
    title: share ? "묶음 수정" : "새 묶음", wide: true,
    body: h("div", { class: "stack ag-form" },
      field("sh-share-name", "묶음 이름", nameInput),
      groups,
      noDash && group("대시보드", check("sh-dash-none", "대시보드·대시보드 폴더", false, () => {}, { disabled: true }), h("p", { class: "help" }, NO_DASH)),
      group("AI 사용", radio("allow", "받는 사람이 자기 AI로 보내도 됨"), radio("deny", "받는 사람이 자기 AI로 보내면 안 됨")),
      check("sh-hide", "근거 파일 이름 숨기기", v.hide_sources, (yes) => { v.hide_sources = yes; })),
    footer: [btn("취소", () => dialog.close()), save],
    onSubmit: () => busy(save, async () => {
      const body = { name: v.name.trim(), items: [...v.items.values()], ai: v.ai, hide_sources: v.hide_sources };
      await api(share ? sharePath(share.id) : "/peer/shares", share ? "PATCH" : "POST", body);
      dialog.close();
      shown = "";
      await load();
    }).catch((error) => dialog.setError(error)),
  });
}

// --- 원본 자료 (§7.5): off unless a person adds one, after seeing what would be copied -------------

const rawPath = (sid) => `${sharePath(sid)}/raw`;

function rawBlock(s) {
  return h("details", { class: "ag-raw", open: rawOpen.has(s.id), ontoggle: (e) => {
    if (!e.target.open) rawOpen.delete(s.id);
    else if (!rawOpen.has(s.id)) {
      rawOpen.add(s.id);
      loadRaw(s.id);
    }
  } }, h("summary", { "data-key": `sh-raw-${s.id}` }, `원본 자료 포함(권장하지 않음)${s.raw.length ? ` · ${num(s.raw.length)}개 넣음` : ""}`),
  h("div", { class: "stack" }, h("p", { class: "help" }, RAW_HELP), s.raw.length > 0 && rawList(s), rawChoices(s)));
}

async function loadRaw(sid) {
  const base = app.base();
  rawOptions.delete(sid);
  paint();
  let found;
  try {
    found = await api(`${rawPath(sid)}/options`);
  } catch (error) {
    found = error;
  }
  if (base !== app.base()) return;
  rawOptions.set(sid, found);
  paint();
}

function rawList(s) {
  return h("ul", { class: "ag-list", "aria-label": `${s.name}에 넣은 원본 자료` }, s.raw.map((r) => h("li", { class: "row ag-actions" },
    h("span", { class: "grow small" }, [`${r.ref} · ${RAW_KINDS[r.kind]} · ${bytes(r.bytes)}`,
      r.kind === "table_snapshot" ? ` · ${num(r.rows)}행${r.rows_cut ? "(앞부분만)" : ""} · ${stamp(r.at)}에 만듦` : ` · 문서 ${num(r.count)}개`,
      !r.ok && h("span", { class: "ag-reason" }, ` · 지금은 보내지 않음: ${r.reason}`)]),
    r.kind === "table_snapshot" && btn("다시 만들기", (e) => send(e.currentTarget, () => api(`${rawPath(s.id)}/${encodeURIComponent(r.id)}/refresh`, "POST")),
      { kind: "small", attrs: { "data-key": `sh-raw-again-${r.id}`, "aria-label": `${r.ref} 다시 만들기` } }),
    btn("빼기", (e) => send(e.currentTarget, () => api(`${rawPath(s.id)}/${encodeURIComponent(r.id)}`, "DELETE")),
      { kind: "quiet small", attrs: { "data-key": `sh-raw-drop-${r.id}`, "aria-label": `${r.ref} 빼기` } }))));
}

function rawChoices(s) {
  const found = rawOptions.get(s.id);
  if (!found) return rawOpen.has(s.id) ? skeleton() : null;
  if (found instanceof Error) {
    return [errorCallout(found), btn("다시 보기", () => loadRaw(s.id), { kind: "small", attrs: { "data-key": `sh-raw-reload-${s.id}` } })];
  }
  const rows = (title, kind, list, about) => group(title, list.length
    ? h("ul", { class: "ag-list ag-items" }, list.map((o) => {
      const added = s.raw.some((r) => r.kind === kind && r.ref === o.ref);
      return h("li", { class: "row ag-actions" }, h("span", { class: "grow small" }, `${o.ref} · ${about(o)}`,
        !o.ok && h("span", { class: "muted" }, ` · ${o.reason}`)),
        o.ok && !added && btn("목록 보고 넣기", () => rawDialog(s, kind, o.ref),
          { kind: "small", attrs: { "data-key": `sh-raw-add-${s.id}-${kind}-${o.ref}`, "aria-label": `${o.ref} 목록 보고 넣기` } }),
        added && h("span", { class: "chip" }, "넣음"));
    }))
    : h("p", { class: "help" }, "넣을 것이 없습니다."));
  return [rows("자료의 문서 글", "source_docs", found.sources, (o) => `문서 ${num(o.documents)}개`),
    rows("표 (만든 때의 내용으로 고정)", "table_snapshot", found.tables, (o) => `${o.source} · ${num(o.rows)}행`)];
}

// The second confirmation: every file or table with its size; the hash of this list goes with the request.
function rawDialog(s, kind, ref) {
  const holder = h("div", { class: "stack" }, skeleton());
  const yes = h("button", { type: "submit", class: "btn danger", "data-key": "sh-raw-ok", disabled: true }, "동의하고 넣기");
  let confirm = "";
  const dialog = openDialog({
    title: `원본 자료 넣기 · ${ref}`, wide: true, body: holder,
    footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }), yes],
    onSubmit: () => busy(yes, async () => {
      await api(rawPath(s.id), "POST", { kind, ref, confirm });
      dialog.close();
      shown = "";
      await load();
    }).catch((error) => dialog.setError(error)),
  });
  api(`${rawPath(s.id)}/preview?kind=${kind}&ref=${encodeURIComponent(ref)}`).then((reply) => {
    confirm = reply.confirm;
    fill(holder,
      callout("warn", [h("p", { class: "message" }, COPIED), h("p", null, HIDDEN_LIMIT)]),
      h("p", { class: "small num" }, `‘${s.name}’ 묶음을 받는 PC에 모두 ${bytes(reply.bytes)}가 복사됩니다.`),
      kind === "table_snapshot" && h("p", { class: "small" }, `${num(reply.rows)}행${reply.rows_cut ? "(앞부분만)" : ""} · 열: ${reply.columns.join(", ")}`,
        reply.left_out.length > 0 && ` · 가려서 뺀 열: ${reply.left_out.join(", ")}`),
      h("ul", { class: "ag-items" }, reply.files.map((f) => h("li", null, `${f.name} · ${bytes(f.size)}`))));
    yes.disabled = false;
  }, (error) => fill(holder, errorCallout(error)));
}

// §8.1: what leaves the PC, shown before a 묶음 is first granted. Resolves true when the person goes on.
function previewDialog(sid, ok) {
  return new Promise((resolve) => {
    let answer = false;
    const holder = h("div", { class: "stack" }, skeleton());
    const yes = ok && h("button", { type: "submit", class: "btn primary", "data-key": "sh-preview-ok", disabled: true }, ok);
    const dialog = openDialog({
      title: "보낼 내용 미리보기", wide: true, body: holder,
      footer: [btn(ok ? "취소" : "닫기", () => dialog.close(), { attrs: { autofocus: true } }), yes],
      onSubmit: () => { answer = true; dialog.close(); },
      onClose: () => resolve(answer),
    });
    api(`${sharePath(sid)}/preview`).then((reply) => {
      fill(holder,
        callout("warn", h("p", { class: "message" }, HIDDEN_LIMIT)),
        h("h3", null, "항목"),
        h("ul", { class: "ag-items" }, reply.items.map((i) => h("li", null, `${i.title} · ${i.kind} · ${num(i.size)}바이트`))),
        h("h3", null, `한 항목이 실제로 보내지는 내용 (${reply.sample?.title || ""})`),
        h("pre", { class: "code wrap ag-sample", tabindex: "0" }, reply.sample?.text || ""));
      if (yes) yes.disabled = false;
    }, (error) => fill(holder, errorCallout(error)));
  });
}

const granted = (sid) => shares.grants.some((g) => g.share === sid && g.level > 0);
const firstGrantSeen = async (sid) => granted(sid) || previewDialog(sid, "이 내용을 공유합니다");

// --- 사람 ----------------------------------------------------------------------------------------

function peopleCard() {
  return card("사람", honest(),
    !peer.peers.length && h("p", { class: "help" }, "연결한 PC가 없습니다. 아래에서 초대 코드를 만들어 보내세요."),
    h("ul", { class: "ag-list" }, peer.peers.map(personRow)));
}

function personRow(p) {
  return h("li", { class: "stack ag-person" },
    h("div", { class: "ag-rowhead" }, h("b", null, p.name), p.state === "removed" && h("span", { class: "chip" }, "연결 끊음"),
      p.last_seen && h("span", { class: "small muted num" }, `마지막 접속 ${stamp(p.last_seen)}`)),
    p.state !== "removed" && [
      !shares.shares.length && h("p", { class: "help" }, "먼저 공유 묶음을 만드세요."),
      shares.shares.map((s) => grantRow(p, s)),
      h("div", { class: "row ag-actions" },
        btn("이름 바꾸기", () => renameDialog(p), { kind: "quiet small", attrs: { "data-key": `sh-rename-${p.id}`, "aria-label": `${p.name} 이름 바꾸기` } }),
        btn("연결 끊기", (e) => disconnect(p, e.currentTarget), { kind: "danger small", attrs: { "data-key": `sh-cut-${p.id}`, "aria-label": `${p.name} 연결 끊기` } }))]);
}

function grantRow(p, s) {
  const grant = shares.grants.find((g) => g.peer === p.id && g.share === s.id && g.level > 0);
  const key = `${p.id} ${s.id}`;
  const pick = grantPick.get(key) || { level: grant?.level || 0, expires: firstExpiry() };
  const change = (part) => { Object.assign(pick, part); grantPick.set(key, pick); };
  const label = `${p.name} ${s.name}`;
  return h("div", { class: "stack ag-grantrow" },
    h("div", { class: "row ag-grant" }, h("span", { class: "grow" }, s.name),
      levelSelect(pick.level, `sh-level-${key}`, `${label} 단계`, (level) => change({ level })),
      expirySelect(pick.expires, `sh-exp-${key}`, `${label} 기한`, (expires) => change({ expires })),
      btn("적용", (e) => apply(p, s, pick, e.currentTarget), { kind: "small", attrs: { "data-key": `sh-apply-${key}`, "aria-label": `${label} 적용` } }),
      grant && btn("권한 거두기", (e) => setGrant(p, s, { level: 0, expires: "none" }, e.currentTarget),
        { kind: "quiet small", attrs: { "data-key": `sh-revoke-${key}`, "aria-label": `${label} 권한 거두기` } })),
    grant && h("p", { class: "small muted num" }, `지금: ${grant.word || levelWord(grant.level)}${grant.expires ? ` · ${stamp(grant.expires)}까지` : " · 무기한"}`));
}

async function apply(p, s, pick, button) {
  if (pick.level > 0 && !(await firstGrantSeen(s.id))) return;
  await setGrant(p, s, pick, button);
}

async function setGrant(p, s, pick, button) {
  await send(button, async () => {
    await api("/peer/grants", "PUT", { peer: p.id, share: s.id, level: pick.level, expires: pick.expires });
    grantPick.delete(`${p.id} ${s.id}`);
  });
}

function renameDialog(p) {
  const input = h("input", { type: "text", class: "input", id: "sh-newname", maxlength: "80", value: p.name, "data-key": "sh-newname" });
  const save = h("button", { type: "submit", class: "btn primary" }, "저장");
  const dialog = openDialog({ title: "이름 바꾸기", body: field("sh-newname", "내가 붙이는 이름", input), footer: [btn("취소", () => dialog.close()), save],
    onSubmit: () => busy(save, async () => {
      await app.api(peerPath(p.id), "PATCH", { name: input.value.trim() });
      dialog.close();
      shown = "";
      await load();
    }).catch((error) => dialog.setError(error)) });
}

async function disconnect(p, button) {
  if (!(await confirmDialog({ title: "연결 끊기", text: `‘${p.name}’과의 연결을 끊을까요? 모든 프로젝트에서 준 권한이 끝납니다. 이미 가져간 사본은 되찾을 수 없습니다.`,
    ok: "연결 끊기", danger: true }))) return;
  await send(button, () => app.api(peerPath(p.id), "DELETE"));
}

// --- 초대 코드, 새 주소 코드 ---------------------------------------------------------------------

const codeBox = (code, key, label) => h("div", { class: "row ag-codebox" }, h("p", { class: "mono ag-code grow", lang: "en", translate: "no" }, code),
  btn("복사", (e) => copyText(code, e.currentTarget.previousElementSibling), { kind: "quiet small", glyph: "copy",
    attrs: { "data-key": key, "aria-label": `${label} 복사` } }));

function inviteCard() {
  const hours = h("select", { class: "input", id: "sh-hours", "data-key": "sh-hours" },
    INVITE_HOURS.map(([value, label]) => h("option", { value: String(value), selected: value === 24 }, label)));
  const make = btn("초대 코드 만들기", (e) => send(e.currentTarget, async () => {
    invite = await app.api("/api/peer/invites", "POST", { hours: Number(hours.value) });
  }), { kind: "small primary", attrs: { "data-key": "sh-invite" } });
  const open = peer.invites.filter((i) => !i.used);
  return card("초대 코드",
    h("div", { class: "row ag-inline" }, field("sh-hours", "기한", hours), make),
    invite && h("div", { class: "stack" }, codeBox(invite.code, "sh-invite-copy", "초대 코드"),
      h("p", { class: "help num" }, `${SEND_ONLY} 한 번만 쓸 수 있고 ${stamp(invite.expires)}까지입니다.`)),
    open.length > 0 && h("ul", { class: "ag-list", "aria-label": "열린 초대" }, open.map((i) => h("li", { class: "row" },
      h("span", { class: "grow small num" }, `${stamp(i.expires)}까지`),
      btn("취소", (e) => send(e.currentTarget, async () => {
        await app.api(`/api/peer/invites/${encodeURIComponent(i.id)}`, "DELETE");
        if (invite?.id === i.id) invite = null;
      }), { kind: "quiet small", attrs: { "data-key": `sh-uninvite-${i.id}`, "aria-label": `${stamp(i.expires)} 초대 취소` } })))));
}

function addressCard() {
  const make = btn("새 주소 코드 만들기", (e) => send(e.currentTarget, async () => {
    addressCode = await app.api("/api/peer/address-code", "POST");
  }), { kind: "small", attrs: { "data-key": "sh-address-code" } });
  return card("새 주소 코드",
    h("p", { class: "help" }, "이 PC의 주소가 바뀌어 상대가 접속하지 못할 때 만들어 보내세요."),
    h("div", { class: "row" }, make),
    addressCode && h("div", { class: "stack" }, codeBox(addressCode.code, "sh-address-copy", "새 주소 코드"), h("p", { class: "help" }, SEND_ONLY)));
}

// --- 기록 ----------------------------------------------------------------------------------------

function auditCard() {
  const who = h("select", { class: "input", id: "sh-audit-peer", "data-key": "sh-audit-peer", onchange: (e) => {
    auditPeer = e.target.value;
    shown = "";
    load();
  } }, h("option", { value: "", selected: !auditPeer }, "모든 사람"),
  peer.peers.map((p) => h("option", { value: p.id, selected: p.id === auditPeer }, p.name)));
  const lines = audit?.lines || [];
  const node = card("기록", field("sh-audit-peer", "사람", who),
    !lines.length && h("p", { class: "help" }, "기록이 없습니다."),
    lines.length > 0 && h("ul", { class: "ag-audit", tabindex: "0", "aria-label": "기록 목록" }, lines.map((line) => h("li", { class: "row" },
      icon(line.action === "refused" ? "warn" : "clock"),
      h("span", { class: "grow small" }, [line.name, ACTIONS[line.action] || line.action, line.title, line.code].filter(Boolean).join(" · ")),
      h("span", { class: "small muted num" }, stamp(line.at))))));
  node.id = "sh-audit-card";
  return node;
}
