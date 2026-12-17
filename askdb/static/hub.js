// 중계 서버 (design-agent §13; docs/agent-contract.md "Phase 4"): the card of 설정 that turns the mode on and off,
// and the view that manages the hub. The view asks for the password while it is locked and reads nothing else then.
// Nothing is polled: a request would keep the admin session alive, which ends after 30 minutes without use.
// What the server says is put on the page as text; a password is sent in a request body and cleared at once.
import { h, fill, btn, busy, bytes, callout, confirmDialog, copyText, downloadFrom, errorCallout, num, openDialog, skeleton,
  switchControl, toast, viewhead, when } from "./ui.js";
import { field, check } from "./agentjobs.js";

const IDLE_MS = 30 * 60 * 1000;
const HOURS = [[1, "1시간"], [24, "1일"], [168, "7일"]];
const WHAT = "중계 서버는 같은 네트워크의 다른 PC들이 서로 꺼져 있을 때도 공유를 주고받도록 맡아 두는 곳입니다.";
const WHAT_MORE = ["맡은 내용은 보내는 PC에서 받는 PC까지 암호화되어 있어, 중계 서버는 읽을 수 없습니다.",
  "중계 서버를 운영하는 사람은 누가 누구와 얼마나 주고받는지 볼 수 있습니다.",
  "이 PC에서 askdb가 켜져 있는 동안에만 동작합니다. 앱은 로그인 항목이나 서비스를 등록하지 않습니다."];
const OFF_TEXT = "끄면 중계 서버가 멈추고 메뉴가 사라집니다. 자료는 남습니다.";
const DEFAULT_BANNER = "기본 비밀번호를 쓰고 있습니다. 바꿔 주세요";
const DEFAULT_START = "기본 비밀번호를 쓰는 동안에는 다른 PC가 접속하는 주소로 시작할 수 없습니다. 비밀번호를 바꾼 뒤 다시 시작하세요.";
const NO_FIREWALL = "askdb는 방화벽을 바꾸지 않습니다. 필요하면 직접 실행하세요.";
const SEND_ONLY = "받을 사람에게만 보내세요";
const SAME_DIGITS = "상대 화면의 숫자와 같은지 전화나 메신저로 확인하세요";
const IDLED = "30분 동안 쓰지 않아 잠갔습니다. 비밀번호를 다시 입력하세요.";
const LIMITS = [["member_mb", "회원당 저장 한도 (MB)"], ["package_mb", "묶음 하나의 최대 크기 (MB)"], ["box_kb", "전달함 글 하나의 최대 크기 (KB)"],
  ["box_waiting", "회원당 대기하는 전달 (개)"], ["per_minute", "회원당 분당 요청 (회)"], ["free_floor_mb", "남겨 둘 디스크 여유 (MB)"],
  ["keep_days", "보관 기간 (일)"], ["unseen_days", "오래 안 보인 회원으로 보는 기간 (일)"]];
const STATES = { active: ["good", "사용 중"], blocked: ["crit", "차단됨"], pending: ["warn", "승인 대기"] };

const passwordInput = (id, autocomplete) => h("input", { type: "password", class: "input", id, "data-key": id, autocomplete });
// Read once: the field is emptied with every attempt, whatever its outcome.
const take = (input) => { const value = input.value; input.value = ""; return value; };
const refusal = (error) => (error.wait > 0
  ? Object.assign(new Error(`${error.message} ${error.wait}초 뒤에 다시 시도하세요.`), { code: error.code }) : error);
const stamp = (value) => (value ? when(typeof value === "number" ? new Date(value * 1000).toISOString() : value) : "없음");

// A dialog with a password field, for a request that needs it. `send(password)` throws to keep it open.
// Resolves true once it went through, false when the person closed it.
function passwordDialog({ title, body = [], ok, danger = false, extra = [], send }) {
  return new Promise((resolve) => {
    let done = false;
    const input = passwordInput("hub-dlg-password", "current-password");
    const yes = h("button", { type: "submit", class: `btn ${danger ? "danger" : "primary"}`, "data-key": "hub-dlg-ok" }, ok);
    const dialog = openDialog({
      title,
      body: h("div", { class: "stack" }, body, field("hub-dlg-password", "중계 서버 비밀번호", input), extra),
      footer: [btn("취소", () => dialog.close()), yes],
      onSubmit: () => busy(yes, async () => {
        await send(take(input));
        done = true;
        dialog.close();
      }).catch((error) => { dialog.setError(refusal(error)); input.focus(); }),
      onClose: () => resolve(done),
    });
  });
}

// --- 설정 > 중계 서버 모드 ------------------------------------------------------------------------

export function hubCard(app, card) {
  let mode = null, failed = null;

  async function load() {
    try { mode = await app.api("/api/hub/mode"); failed = null; app.setHub(mode.on); } catch (error) { failed = error; }
    paint();
  }

  async function turnOn() {
    await passwordDialog({
      title: "중계 서버 모드 켜기", ok: "켜기",
      body: [h("p", null, WHAT), WHAT_MORE.map((line) => h("p", null, line))],
      send: async (password) => {
        mode = await app.api("/api/hub/mode", "POST", { on: true, password });
        app.setHub(true);
      },
    });
    await load();
  }

  async function turnOff() {
    if (await confirmDialog({ title: "중계 서버 모드 끄기", text: OFF_TEXT, ok: "끄기" })) {
      try {
        const now = await app.api("/api/hub/mode");
        const open = now.unlocked || await passwordDialog({ title: "비밀번호 확인", ok: "확인",
          send: (password) => app.api("/api/hub/unlock", "POST", { password }) });
        if (open) {
          await app.api("/api/hub/mode", "POST", { on: false });
          app.setHub(false);
          toast("중계 서버 모드를 껐습니다.");
        }
      } catch (error) {
        app.fail(refusal(error));
      }
    }
    await load();
  }

  function paint() {
    if (failed) { fill(card, errorCallout(failed, "중계 서버 상태를 불러오지 못했습니다."), btn("다시 시도", load)); return; }
    if (!mode) { fill(card, skeleton()); return; }
    fill(card,
      mode.problem && callout("warn", h("p", { class: "message" }, mode.problem)),
      switchControl({ label: "중계 서버 모드", checked: mode.on, key: "set-hub", onchange: (next) => (next ? turnOn() : turnOff()) }),
      h("p", { class: "help" }, WHAT));
  }

  return { load };
}

// --- the view ------------------------------------------------------------------------------------

let app = null, root = null, content = null, head = null, headFor = "";
let seq = 0, idle = null;
let hub = null, invites = null, members = null, usage = null, lines = [], next = null, code = null, startNote = "";
let boxes = null;

export function init(given) {
  app = given;
  root = document.getElementById("v-hub");
  content = h("div", { class: "column" });
  root.append(h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "중계 서버 내용" }, content));
}

function forget() {
  seq += 1;
  clearTimeout(idle);
  hub = invites = members = usage = code = boxes = null;
  lines = [];
  next = null;
  startNote = "";
}

export function reset() {
  forget();
  if (content) fill(content);
}

export function leave() { reset(); }

export function paint() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const made = viewhead({ title: "중계 서버" });
  if (head) head.replaceWith(made);
  else root.prepend(made);
  head = made;
}

export async function enter() {
  forget();
  const turn = seq;
  fill(content, skeleton());
  let mode;
  try {
    mode = await app.api("/api/hub/mode");
  } catch (error) {
    if (turn === seq) fill(content, errorCallout(error, "중계 서버 상태를 불러오지 못했습니다."), btn("다시 시도", enter));
    return;
  }
  if (turn !== seq) return;
  app.setHub(mode.on);
  if (!mode.on) return;
  if (mode.unlocked) await loadAll();
  else lockScreen(mode);
}

// Everything the admin session allowed goes off the page; only the password is asked for.
function lockScreen(mode = null, note = "") {
  forget();
  const input = passwordInput("hub-password", "current-password");
  const problem = h("div", { class: "stack" });
  const yes = h("button", { type: "submit", class: "btn primary", "data-key": "hub-unlock" }, "잠금 해제");
  const form = h("form", { class: "card pad stack hub-lock", novalidate: true },
    h("h2", { class: "section-title" }, "잠겨 있습니다"), note && h("p", { class: "help", role: "status" }, note),
    mode?.problem && callout("warn", h("p", { class: "message" }, mode.problem)),
    field("hub-password", "중계 서버 비밀번호", input), problem, h("div", { class: "row" }, yes));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    busy(yes, async () => {
      await app.api("/api/hub/unlock", "POST", { password: take(input) });
      await enter();
    }).catch((error) => { fill(problem, errorCallout(refusal(error))); input.focus(); });
  });
  fill(content, form);
  if (mode?.wait > 0) fill(problem, callout("warn", h("p", null, `${mode.wait}초 뒤에 다시 시도하세요.`)));
}

// The server ends an idle session by itself; the page stops showing the data at the same time.
function touch() {
  clearTimeout(idle);
  idle = setTimeout(() => lockScreen(null, IDLED), IDLE_MS);
}

async function call(path, method, body) {
  const reply = await app.api(path, method, body);
  touch();
  return reply;
}

function failed(error) {
  if (error.code === "hub_locked") lockScreen();
  else app.fail(refusal(error));
}

const act = (button, work) => busy(button, async () => {
  try { await work(); } catch (error) { failed(error); }
});

const READS = {
  hub: async () => { hub = await call("/api/hub"); },
  invites: async () => { invites = (await call("/api/hub/invites")).invites; },
  members: async () => { members = (await call("/api/hub/members")).members; },
  usage: async () => { usage = await call("/api/hub/usage"); },
  log: async () => { const page = await call("/api/hub/log"); lines = page.lines; next = page.next; },
};

// Reads the named parts again and paints what shows them.
async function reread(...parts) {
  const turn = seq;
  await Promise.all(parts.map((part) => READS[part]()));
  if (turn !== seq || !boxes) return;
  for (const part of parts) for (const paintPart of PAINTS[part]) paintPart();
}

async function loadAll() {
  const turn = seq;
  try {
    await Promise.all(Object.values(READS).map((read) => read()));
  } catch (error) {
    if (turn !== seq) return;
    if (error.code === "hub_locked") lockScreen();
    else fill(content, errorCallout(error, "중계 서버 정보를 불러오지 못했습니다."), btn("다시 시도", enter));
    return;
  }
  if (turn !== seq) return;
  boxes = Object.fromEntries(["banner", "status", "firewall", "invites", "pending", "members", "usage", "log", "backup", "settings", "data"]
    .map((name) => [name, h("div", { class: "hub-part" })]));
  const lock = btn("잠그기", (e) => act(e.currentTarget, async () => {
    await app.api("/api/hub/lock", "POST");
    lockScreen(null, "잠갔습니다.");
  }), { kind: "small", glyph: "lock", attrs: { "data-key": "hub-lock" } });
  fill(content, boxes.banner,
    h("div", { class: "row hub-note" }, h("p", { class: "help grow" }, hub.note), lock),
    boxes.status, boxes.firewall, boxes.invites, boxes.pending, boxes.members, boxes.usage, boxes.log, boxes.backup,
    boxes.settings, boxes.data);
  for (const paintPart of [paintBannerPart, paintStatus, paintFirewall, paintInvites, paintPending, paintMembers, paintUsage, paintLog,
    paintBackup, paintSettings, paintData]) paintPart();
}

const card = (title, ...children) => h("section", { class: "card pad stack hub-card" }, h("h2", { class: "section-title" }, title), ...children);

const changeButton = (key, label = "비밀번호 변경") => btn(label, passwordChange, { kind: "small", attrs: { "data-key": key } });

function paintBannerPart() {
  fill(boxes.banner, hub.default_password && callout("warn", h("p", { class: "message" }, DEFAULT_BANNER),
    { action: changeButton("hub-banner-password") }));
}

// --- 상태 ----------------------------------------------------------------------------------------

function paintStatus() {
  const chosen = hub.candidates.some((c) => c.address === hub.address);
  const address = h("select", { class: "input", id: "hub-address", "data-key": "hub-address", disabled: hub.running || null },
    !chosen && h("option", { value: hub.address || "", selected: true }, hub.address || "주소를 고르세요"),
    hub.candidates.map((c) => h("option", { value: c.address, selected: c.address === hub.address }, `${c.address} · ${c.label}`)));
  const port = h("input", { type: "number", class: "input", id: "hub-port", min: "1", max: "65535", step: "1", value: String(hub.port),
    "data-key": "hub-port", disabled: hub.running || null });
  const toggle = hub.running
    ? btn("중지", (e) => act(e.currentTarget, async () => { hub = await call("/api/hub/stop", "POST"); startNote = ""; paintStatus(); }),
      { kind: "small", attrs: { "data-key": "hub-stop" } })
    : btn("시작", (e) => act(e.currentTarget, async () => {
      try {
        hub = await call("/api/hub/start", "POST", { address: address.value, port: Number(port.value) });
        startNote = "";
      } catch (error) {
        if (error.code !== "default_password") throw error;
        startNote = DEFAULT_START;
      }
      paintStatus();
    }), { kind: "small primary", attrs: { "data-key": "hub-start" } });
  fill(boxes.status, card("상태",
    h("p", { class: "row", role: "status" }, h("span", { class: `chip ${hub.running ? "good" : ""}`.trim() }, hub.running ? "실행 중" : "멈춤"),
      h("span", { class: "small muted num" }, `회원 ${num(hub.members)}명 · 가입 대기 ${num(hub.pending)}건`)),
    h("div", { class: "row hub-inline" }, field("hub-address", "접속받을 주소", address), h("div", { class: "hub-port" }, field("hub-port", "포트", port)),
      toggle),
    startNote && callout("warn", h("p", null, startNote), { action: changeButton("hub-start-password") }),
    hub.error && callout("crit", h("p", { class: "message" }, hub.error))));
}

function paintFirewall() {
  const wall = hub.firewall || {};
  fill(boxes.firewall, card("방화벽",
    wall.os && h("p", { class: "help" }, `운영 체제: ${wall.os}`),
    wall.command && h("div", { class: "row hub-codebox" }, h("p", { class: "grow hub-code" }, wall.command),
      btn("복사", (e) => copyText(wall.command, e.currentTarget.previousElementSibling), { kind: "quiet small", glyph: "copy",
        attrs: { "data-key": "hub-firewall-copy", "aria-label": "방화벽 명령 복사" } })),
    wall.note && h("p", { class: "help" }, wall.note),
    !(wall.note || "").includes("바꾸지 않습니다") && h("p", { class: "help" }, NO_FIREWALL)));
}

// --- 허브 코드, 가입 대기, 회원 -----------------------------------------------------------------

function paintInvites() {
  const hours = h("select", { class: "input", id: "hub-hours", "data-key": "hub-hours" },
    HOURS.map(([n, word]) => h("option", { value: String(n), selected: n === 24 }, word)));
  const make = btn("만들기", (e) => act(e.currentTarget, async () => {
    code = await call("/api/hub/invites", "POST", { hours: Number(hours.value) });
    await reread("invites");
  }), { kind: "small primary", attrs: { "data-key": "hub-invite" } });
  fill(boxes.invites, card("허브 코드",
    h("div", { class: "row hub-inline" }, field("hub-hours", "기한", hours), make),
    code && h("div", { class: "stack" },
      h("div", { class: "row hub-codebox" }, h("p", { class: "grow hub-code" }, code.code),
        btn("복사", (e) => copyText(code.code, e.currentTarget.previousElementSibling), { kind: "quiet small", glyph: "copy",
          attrs: { "data-key": "hub-code-copy", "aria-label": "허브 코드 복사" } })),
      h("p", { class: "help" }, `${SEND_ONLY} · ${stamp(code.expires)}까지`)),
    invites.length
      ? h("ul", { class: "hub-list" }, invites.map((i) => h("li", { class: "row hub-row" },
        h("span", { class: "grow" }, `${stamp(i.expires)}까지`, i.used && h("span", { class: "chip" }, "사용됨")),
        btn("취소", (e) => act(e.currentTarget, async () => {
          await call(`/api/hub/invites/${encodeURIComponent(i.id)}`, "DELETE");
          if (code?.id === i.id) code = null;
          await reread("invites");
        }), { kind: "small", attrs: { "data-key": `hub-invite-${i.id}`, "aria-label": `${stamp(i.expires)}까지인 코드 취소` } }))))
      : h("p", { class: "help" }, "만든 코드가 없습니다.")));
}

const memberPath = (id, verb) => `/api/hub/members/${encodeURIComponent(id)}/${verb}`;

const memberAction = (member, verb, label, { kind = "small", confirm = null } = {}) => btn(label, async (e) => {
  const button = e.currentTarget;
  if (confirm && !(await confirmDialog(confirm))) return;
  await act(button, async () => {
    await call(memberPath(member.id, verb), "POST");
    await reread("members", "hub", "usage");
  });
}, { kind, attrs: { "data-key": `hub-${verb}-${member.id}`, "aria-label": `${member.name} ${label}` } });

function paintPending() {
  const waiting = members.filter((m) => m.state === "pending");
  fill(boxes.pending, card("가입 대기",
    h("div", { class: "row" }, btn("새로고침", (e) => act(e.currentTarget, () => reread("members", "hub")),
      { kind: "quiet small", glyph: "sync", attrs: { "data-key": "hub-pending-reload" } })),
    waiting.length
      ? h("ul", { class: "hub-list" }, waiting.map((m) => h("li", { class: "stack hub-person" },
        h("p", null, h("b", null, m.name), h("span", { class: "muted small" }, ` · ${m.host}`)),
        h("p", { class: "help" }, "확인 숫자"), h("p", { class: "hub-digits num" }, m.digits),
        h("p", { class: "help" }, SAME_DIGITS),
        h("div", { class: "row" }, memberAction(m, "approve", "승인", { kind: "small primary" }), memberAction(m, "reject", "거절")))))
      : h("p", { class: "help" }, "기다리는 가입이 없습니다.")));
}

function paintMembers() {
  const joined = members.filter((m) => m.state !== "pending");
  fill(boxes.members, card("회원", joined.length
    ? h("ul", { class: "hub-list" }, joined.map((m) => {
      const [tone, word] = STATES[m.state] || ["", m.state];
      return h("li", { class: "row hub-row" },
        h("div", { class: "grow" },
          h("p", null, h("b", null, m.name), " ", h("span", { class: `chip ${tone}`.trim() }, word)),
          h("p", { class: "small muted num" }, `${m.host} · 마지막 접속 ${stamp(m.last_seen)} · ${bytes(m.bytes)}`)),
        m.state === "blocked"
          ? memberAction(m, "unblock", "차단 풀기", { confirm: { title: "차단 풀기", ok: "차단 풀기",
            text: `‘${m.name}’의 차단을 풀까요? 다시 이 중계 서버를 쓸 수 있습니다.` } })
          : memberAction(m, "block", "차단", { confirm: { title: "차단", ok: "차단", danger: true,
            text: `‘${m.name}’을 차단할까요? 차단을 풀 때까지 이 중계 서버를 쓸 수 없습니다.` } }),
        memberAction(m, "remove", "내보내기", { kind: "danger small", confirm: { title: "내보내기", ok: "내보내기", danger: true,
          text: `‘${m.name}’을 내보낼까요? 다시 쓰려면 새 허브 코드로 가입해야 합니다.` } }));
    }))
    : h("p", { class: "help" }, "아직 회원이 없습니다.")));
}

// --- 보관함, 기록 --------------------------------------------------------------------------------

function paintUsage() {
  const s = usage.settings;
  const clean = btn("지금 정리", (e) => act(e.currentTarget, async () => {
    const { removed } = await call("/api/hub/cleanup", "POST");
    toast(`정리했습니다. 묶음 ${num(removed.packages)}개, 전달 ${num(removed.boxed)}개, ${bytes(removed.bytes)}를 지웠습니다.`, { ms: 8000 });
    await reread("usage", "log");
  }), { kind: "small", attrs: { "data-key": "hub-cleanup" } });
  fill(boxes.usage, card("보관함 사용량",
    h("p", { class: "num" }, `묶음 ${num(usage.packages)}개 (${bytes(usage.package_bytes)}) · 대기 전달 ${num(usage.boxed)}개 (${bytes(usage.boxed_bytes)})`),
    h("p", { class: "small muted num" }, `디스크 여유 ${bytes(usage.free_bytes)} · 마지막 정리 ${stamp(usage.last_cleanup)}`),
    h("p", { class: "help num" }, `회원당 ${num(s.member_mb)}MB · 묶음 하나 ${num(s.package_mb)}MB · 대기 ${num(s.box_waiting)}개 · `
      + `여유 하한 ${num(s.free_floor_mb)}MB · 보관 ${num(s.keep_days)}일`),
    usage.per_member.length > 0 && h("ul", { class: "hub-list" }, usage.per_member.map((m) => h("li", { class: "row hub-row" },
      h("span", { class: "grow" }, m.name), h("span", { class: "small muted num" }, `${bytes(m.bytes)} · 대기 ${num(m.boxed)}개`)))),
    h("p", { class: "help" }, "내용은 암호화되어 있어 볼 수 없습니다."),
    h("div", { class: "row" }, clean)));
}

function paintLog() {
  const more = next !== null && next !== undefined && btn("더 보기", (e) => act(e.currentTarget, async () => {
    const page = await call(`/api/hub/log?after=${encodeURIComponent(next)}`);
    lines = lines.concat(page.lines);
    next = page.lines.length ? page.next : null;
    paintLog();
  }), { kind: "quiet small", attrs: { "data-key": "hub-log-more" } });
  fill(boxes.log, card("기록",
    lines.length
      ? h("ul", { class: "hub-list hub-log", "data-scroll": "hub-log" }, lines.map((line) => h("li", { class: "row small num" },
        h("span", { class: "muted" }, stamp(line.at)), h("span", { class: "grow" }, [line.member, line.action].filter(Boolean).join(" · ")),
        h("span", { class: "muted" }, [line.bytes ? bytes(line.bytes) : "", line.code].filter(Boolean).join(" · ")))))
      : h("p", { class: "help" }, "아직 기록이 없습니다."),
    more && h("div", { class: "row" }, more)));
}

// --- 백업과 복원 ---------------------------------------------------------------------------------

function paintBackup() {
  const file = h("input", { type: "file", class: "input", id: "hub-file", accept: ".zip", "data-key": "hub-file" });
  const password = passwordInput("hub-restore-password", "current-password");
  const restore = btn("복원", async (e) => {
    const button = e.currentTarget;
    const chosen = file.files[0];
    if (!chosen || !password.value) { app.fail(new Error("백업 파일과 비밀번호를 모두 넣으세요.")); return; }
    if (!(await confirmDialog({ title: "중계 서버 복원", ok: "복원", danger: true,
      text: "지금의 중계 서버 자료를 백업 내용으로 바꿉니다. 중계 서버는 먼저 멈춥니다." }))) { password.value = ""; return; }
    await act(button, async () => {
      const form = new FormData();
      form.append("file", chosen);
      form.append("password", take(password));
      await call("/api/hub/restore", "POST", form);
      toast("복원했습니다.");
      await enter();
    });
  }, { kind: "small", attrs: { "data-key": "hub-restore" } });
  const download = btn("백업 받기", (e) => act(e.currentTarget, async () => {
    if (await downloadFrom("/api/hub/backup", "hub-backup.zip")) { touch(); return; }
    if (!(await app.api("/api/hub/mode")).unlocked) lockScreen();  // the refusal was the session's end
  }), { kind: "small", glyph: "down", attrs: { "data-key": "hub-backup" } });
  fill(boxes.backup, card("백업과 복원",
    h("p", { class: "help" }, "회원 정보와 설정을 담습니다. 보관 중인 묶음은 넣지 않으며 필요할 때 다시 올라옵니다."),
    h("div", { class: "row" }, download),
    h("div", { class: "block stack" },
      field("hub-file", "복원할 백업 파일", file), field("hub-restore-password", "중계 서버 비밀번호", password),
      h("div", { class: "row" }, restore))));
}

// --- 설정, 비밀번호, 자료 삭제 --------------------------------------------------------------------

function paintSettings() {
  const s = hub.settings;
  const numbers = LIMITS.map(([key, label]) => [key, h("input", { type: "number", class: "input", id: `hub-${key}`, min: "0",
    step: "1", value: String(s[key]), "data-key": `hub-${key}` }), label]);
  const directory = h("select", { class: "input", id: "hub-directory", "data-key": "hub-directory" },
    h("option", { value: "open", selected: s.directory === "open" }, "회원끼리 목록을 볼 수 있음"),
    h("option", { value: "closed", selected: s.directory === "closed" }, "아이디를 아는 회원만 찾을 수 있음"));
  let mailbox = !!s.mailbox;
  const save = h("button", { type: "submit", class: "btn primary small", "data-key": "hub-settings-save" }, "저장");
  const form = h("form", { class: "stack" },
    h("div", { class: "hub-fields" }, numbers.map(([key, input, label]) => field(`hub-${key}`, label, input)),
      field("hub-directory", "회원 목록", directory)),
    check("hub-mailbox", "보관함 사용 (상대 PC가 꺼져 있어도 맡아 둠)", mailbox, (value) => { mailbox = value; }),
    h("p", { class: "help" }, "가입 승인: 항상 승인 필요"),
    h("div", { class: "row" }, save));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    act(save, async () => {
      const body = Object.fromEntries(numbers.map(([key, input]) => [key, Number(input.value)]));
      const reply = await call("/api/hub/settings", "PUT", { ...body, directory: directory.value, mailbox });
      hub.settings = reply.settings;
      toast("저장했습니다.");
      await reread("usage");
      paintSettings();
    });
  });
  fill(boxes.settings, card("설정", form, h("div", { class: "block" }, h("div", { class: "row" }, changeButton("hub-password-change")))));
}

function passwordChange() {
  const current = passwordInput("hub-current", "current-password");
  const made = passwordInput("hub-new", "new-password");
  const again = passwordInput("hub-again", "new-password");
  const yes = h("button", { type: "submit", class: "btn primary", "data-key": "hub-password-ok" }, "바꾸기");
  const dialog = openDialog({
    title: "비밀번호 변경",
    body: h("div", { class: "stack" }, field("hub-current", "현재 비밀번호", current),
      field("hub-new", "새 비밀번호", made, "4자 이상이며, 8자 이상을 권합니다."), field("hub-again", "새 비밀번호 다시 입력", again)),
    footer: [btn("취소", () => dialog.close()), yes],
    onSubmit: () => {
      const old = take(current), first = take(made), second = take(again);
      if (first.length < 4 || first !== second) {
        dialog.setError(new Error(first !== second ? "새 비밀번호가 서로 다릅니다." : "새 비밀번호는 4자 이상이어야 합니다."));
        return;
      }
      busy(yes, async () => {
        await call("/api/hub/password", "POST", { current: old, new: first });
        dialog.close();
        toast("비밀번호를 바꿨습니다.");
        startNote = "";
        await reread("hub");
      }).catch((error) => {
        if (error.code === "hub_locked") { dialog.close(); lockScreen(); } else dialog.setError(refusal(error));
      });
    },
  });
}

function paintData() {
  const remove = btn("중계 서버 자료 삭제", () => {
    const confirmText = h("input", { type: "text", class: "input", id: "hub-confirm", "data-key": "hub-confirm", autocomplete: "off" });
    passwordDialog({
      title: "중계 서버 자료 삭제", ok: "삭제", danger: true,
      body: [h("p", null, "회원, 보관함, 기록이 모두 지워지고 중계 서버 모드가 꺼집니다. 되돌릴 수 없습니다.")],
      extra: field("hub-confirm", "확인을 위해 ‘삭제’를 입력하세요", confirmText),
      send: async (password) => {
        if (confirmText.value.trim() !== "삭제") throw new Error("‘삭제’를 정확히 입력하세요.");
        try {
          await call("/api/hub/data", "DELETE", { password, confirm: "삭제" });
        } catch (error) {
          if (error.code !== "hub_locked") throw error;
          lockScreen();
          return;
        }
        toast("중계 서버 자료를 지웠습니다.");
        app.setHub(false);
      },
    });
  }, { kind: "danger small", glyph: "trash", attrs: { "data-key": "hub-delete" } });
  fill(boxes.data, card("자료 삭제", h("p", { class: "help" }, "모드를 끄면 자료는 남습니다. 완전히 지우려면 여기에서 삭제하세요."),
    h("div", { class: "row" }, remove)));
}

const PAINTS = { hub: [paintBannerPart, paintStatus, paintFirewall], invites: [paintInvites], members: [paintPending, paintMembers],
  usage: [paintUsage], log: [paintLog] };
