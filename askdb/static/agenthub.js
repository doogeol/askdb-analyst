// 허브 (design-agent §13; docs/agent-contract.md "Phase 4", the member side): 허브 코드 넣기, the hubs this PC is on,
// and their directory, where a PC is picked by name. Everything a hub or another PC says is put on the page as text.
import { h, icon, fill, btn, busy, callout, confirmDialog, errorCallout, openDialog, skeleton, when } from "./ui.js";
import { field } from "./agentjobs.js";

const POLL_MS = 10000;  // only while this tab is on screen and a membership waits for approval
const JOIN_MS = 5000;  // GET /api/peer/joins, only while the request dialog is open
const STATES = { pending: ["warn", "승인 기다리는 중"], active: ["good", "연결됨"], refused: ["crit", "받지 않음"], error: ["crit", "연결 안 됨"] };
const SAME_DIGITS = "상대 화면의 숫자와 같은지 전화나 메신저로 확인하세요";
const HUB_DIGITS = "중계 서버 관리자 화면의 확인 숫자와 같은지 확인하세요";
const ABOUT = "중계 서버는 상대 PC가 꺼져 있을 때 자료를 맡아 두는 곳입니다. 받을 PC만 열 수 있게 암호화해서 올리며, "
  + "중계 서버를 관리하는 사람은 누가 누구와 얼마나 주고받는지만 볼 수 있습니다. 내 묶음을 올리려면 '나의 작업 공유하기'에서 공유를 켜야 합니다.";

let app = null, box = null, hooks = null;
let peer = null, hubs = null, failed = null;  // GET /api/peer, GET /api/peer/hubs
let listed = new Map();  // hub id -> {members} | {error}
let seq = 0, timer = null, shown = "", on = false;

export function init(given, container, given_hooks) {
  app = given;
  box = container;
  hooks = given_hooks;
}

export function reset() {
  leave();
  seq += 1;
  peer = hubs = failed = null;
  listed = new Map();
  shown = "";
  if (box) fill(box);
}

export function enter() {
  on = true;
  shown = "";
  paint();
  load();
}

export function leave() {
  on = false;
  clearTimeout(timer);
  timer = null;
}

const hubPath = (id) => `/api/peer/hubs/${encodeURIComponent(id)}`;
const stamp = (value) => (typeof value === "number" ? when(new Date(value * 1000).toISOString()) : when(value));
const card = (title, ...children) => h("section", { class: "card pad stack ag-card" }, h("h2", { class: "section-title" }, title), ...children);

async function load() {
  const turn = ++seq;
  clearTimeout(timer);
  try {
    const found = await app.api("/api/peer");
    const list = found.available ? (await app.api("/api/peer/hubs")).hubs : [];
    if (turn !== seq) return;
    peer = found;
    hubs = list;
    failed = null;
  } catch (error) {
    if (turn !== seq) return;
    failed = error;
  }
  paintChanged();
  if (on && !document.hidden && hubs?.some((x) => x.state === "pending")) timer = setTimeout(load, POLL_MS);
}

// The poll repaints only when an answer changed, so that a pasted code is not lost under the person's hands.
function paintChanged() {
  const now = JSON.stringify([peer?.available, hubs, [...listed], failed?.message]);
  if (now === shown) return;
  shown = now;
  paint();
}

export function paint() {
  if (!box) return;
  if (failed && !hubs) {
    fill(box, errorCallout(failed, "허브 정보를 불러오지 못했습니다."), btn("다시 보기", load, { kind: "small", attrs: { "data-key": "hb-reload" } }));
  } else if (!hubs) {
    fill(box, skeleton());
  } else if (!peer.available) {
    fill(box, callout("info", h("p", { class: "message" }, peer.reason)));
  } else {
    fill(box, failed && errorCallout(failed), codeCard(), hubsCard());
  }
}

function codeCard() {
  const code = h("textarea", { class: "input ag-code", id: "hb-code", rows: "3", spellcheck: "false", autocomplete: "off", "data-key": "hb-code" });
  const enter_ = btn("허브에 넣기", (e) => busy(e.currentTarget, async () => {
    await app.api("/api/peer/hubs", "POST", { code: code.value.trim() });
    code.value = "";
    shown = "";
    await load();
  }).catch(app.fail), { kind: "small primary", attrs: { "data-key": "hb-enrol" } });
  return card("허브 코드 넣기",
    h("p", { class: "help" }, ABOUT),
    field("hb-code", "허브 코드", code, "중계 서버 관리자에게서 받은 PH1- 로 시작하는 코드를 붙여 넣으세요."),
    h("div", { class: "row" }, enter_));
}

function hubsCard() {
  return card("연결한 허브",
    !hubs.length && h("p", { class: "help" }, "넣은 허브가 없습니다. 허브가 없어도 같은 네트워크에서는 직접 주고받을 수 있습니다."),
    h("ul", { class: "ag-list" }, hubs.map(hubRow)));
}

function hubRow(hub) {
  const [kind, word] = STATES[hub.state] || STATES.error;
  const name = `${hub.host}:${hub.port}`;
  const members = listed.get(hub.id);
  return h("li", { class: "stack ag-person" },
    h("div", { class: "ag-rowhead" }, h("b", null, name), h("span", { class: `chip ${kind}` }, word),
      hub.last_ok && h("span", { class: "small muted num" }, `마지막 확인 ${stamp(hub.last_ok)}`)),
    hub.error && callout("warn", h("p", { class: "message" }, hub.error)),
    hub.state === "pending" && h("div", { class: "stack" }, h("p", { class: "ag-digits num" }, hub.digits), h("p", { class: "help" }, HUB_DIGITS)),
    h("div", { class: "row ag-actions" },
      hub.state === "active" && btn("명단 보기", (e) => readMembers(hub, e.currentTarget), { kind: "small", attrs: { "data-key": `hb-members-${hub.id}`, "aria-label": `${name} 명단 보기` } }),
      btn("나가기", (e) => leaveHub(hub, name, e.currentTarget), { kind: "danger small", attrs: { "data-key": `hb-leave-${hub.id}`, "aria-label": `${name} 나가기` } })),
    members && membersList(hub, members));
}

function membersList(hub, found) {
  if (found.error) return errorCallout(found.error, "명단을 불러오지 못했습니다.");
  if (!found.members.length) return h("p", { class: "help" }, "이 허브에 다른 PC가 없습니다.");
  return h("ul", { class: "ag-list", "aria-label": "디렉터리" }, found.members.map((m) => h("li", { class: "row" },
    h("span", { class: "grow" }, m.name), m.last_seen > 0 && h("span", { class: "small muted num" }, `마지막 접속 ${stamp(m.last_seen)}`),
    m.paired ? h("span", { class: "chip" }, "짝지은 PC")
      : btn("공유 요청 보내기", (e) => askPair(hub, m, e.currentTarget), { kind: "small", attrs: { "data-key": `hb-pair-${m.id}`, "aria-label": `${m.name} 공유 요청 보내기` } }))));
}

async function readMembers(hub, button) {
  await busy(button, async () => {
    try {
      listed.set(hub.id, await app.api(`${hubPath(hub.id)}/members`));
    } catch (error) {
      listed.set(hub.id, { error });
    }
    shown = "";
    paintChanged();
  }).catch(app.fail);
}

async function leaveHub(hub, name, button) {
  if (!(await confirmDialog({ title: "허브 나가기", text: `‘${name}’ 허브에서 나갈까요? 이 허브에 올린 꾸러미는 지워집니다.`, ok: "나가기", danger: true }))) return;
  await busy(button, async () => {
    await app.api(hubPath(hub.id), "DELETE");
    listed.delete(hub.id);
    hooks.changed();
    shown = "";
    await load();
  }).catch(app.fail);
}

// Picking a member by name: both screens show the digits of the two keys, and the other person approves as usual.
async function askPair(hub, member, button) {
  await busy(button, async () => {
    const made = await app.api(`${hubPath(hub.id)}/pair`, "POST", { member: member.id });
    requestDialog(made);
  }).catch(app.fail);
}

function requestDialog(made) {
  let alive = true, timeout = null;
  const state = h("p", { class: "small", role: "status" }, "승인 기다리는 중");
  const done = h("div", { class: "row", hidden: true },
    btn("내 구독 관리로", () => { dialog.close(); app.go("agent", app.state.id, { tab: "subs" }); }, { kind: "small primary", attrs: { "data-key": "hb-to-subs" } }));
  const dialog = openDialog({ title: `${made.peer_name}에게 공유 요청`,
    body: h("div", { class: "stack" }, h("p", { class: "ag-digits num" }, made.digits), h("p", { class: "help" }, SAME_DIGITS),
      h("p", { class: "help" }, "상대가 승인하면 여기에 표시됩니다. 창을 닫아도 요청은 남습니다."), state, done),
    footer: [btn("닫기", () => dialog.close(), { attrs: { autofocus: true } })],
    onClose: () => { alive = false; clearTimeout(timeout); } });
  const poll = async () => {
    if (!alive) return;
    let found = null;
    try {
      found = (await app.api("/api/peer/joins")).joins.find((j) => j.join === made.join);
    } catch {
      found = undefined;
    }
    if (!alive) return;
    if (found?.state === "approved") {
      fill(state, icon("check"), " 승인되었습니다. 내 구독 관리에서 구독을 추가하세요.");
      done.hidden = false;
      return;
    }
    if (found?.state === "refused") {
      fill(state, "상대가 거절했습니다.");
      return;
    }
    timeout = setTimeout(poll, JOIN_MS);
  };
  timeout = setTimeout(poll, JOIN_MS);
}
