// 연결 선택: what the desktop app opens at start. Everything it does is asked of the app through the
// window's shim (`window.__askdb`); in a browser there is none and the page says so.
import { btn, busy, callout, h, fill, icon, openDialog, openMenu, confirmDialog, switchControl, toast } from "./ui.js";

const root = document.getElementById("launcher");
let state = null;
const picked = new Set();

const host = () => window.__askdb;
const call = async (name, ...args) => host().call(name, ...args);
const show = (error) => toast(error.message || String(error));

async function refresh(next) {
  state = next || await call("state");
  for (const id of picked) if (!state.connections.some((conn) => conn.id === id)) picked.delete(id);
  paint();
}

const storageButton = (key) => btn("저장 위치 변경", (e) => busy(e.currentTarget, () => call("storage").catch(show)),
  { kind: "small", attrs: { "data-key": key } });

function row(conn) {
  const box = h("input", { type: "checkbox", "data-key": `pick-${conn.id}`, checked: picked.has(conn.id),
    onchange: (e) => { picked[e.target.checked ? "add" : "delete"](conn.id); paint(); } });
  const open = btn("열기", (e) => busy(e.currentTarget, () => call("open_one", conn.id).catch(show)),
    { kind: "small", attrs: { "data-key": `open-${conn.id}`, "aria-label": `${conn.label} 열기` } });
  const inBrowser = { label: "브라우저에서 열기", onSelect: () => call("browser", conn.id).catch(show) };
  const more = btn(null, (e) => openMenu(e.currentTarget, conn.kind !== "ssh" ? [inBrowser] : [
    { label: "연결 고치기", onSelect: () => edit(conn) },
    { label: "연결 테스트", onSelect: () => tryOut(conn) },
    inBrowser,
    { label: "서버의 askdb 끄기", onSelect: () => call("stop_server", conn.id).then((said) => toast(said)).catch(show) },
    "sep",
    { label: "연결 지우기", danger: true, onSelect: () => remove(conn) },
  ]), { kind: "quiet iconbtn small", glyph: "more", menu: false,
    attrs: { "aria-label": `${conn.label} 더 보기`, "aria-haspopup": "menu", "data-key": `more-${conn.id}` } });
  const error = conn.error && callout("crit", h("p", { class: "message" }, conn.error.message), {
    action: conn.error.code === "hostkey_unknown"
      ? btn("터미널 열기", () => call("terminal", conn.id).catch(show), { kind: "small" }) : null,
  });
  return h("div", { class: "conn", "data-picked": picked.has(conn.id) ? "" : null },
    h("label", { class: "check" }, box, h("span", { class: "conn-name" },
      h("span", null, conn.label), h("span", { class: "help mono" }, conn.sub))),
    conn.kind === "local" && storageButton("local-storage"), open, more, error);
}

function paint() {
  const all = state.connections;
  const remember = h("input", { type: "checkbox", checked: state.remember, "data-key": "remember",
    onchange: (e) => { state.remember = e.target.checked; } });
  fill(root,
    h("header", null, h("h1", null, icon("askdb"), "askdb"),
      btn("설정", settings, { kind: "quiet small", glyph: "gear", attrs: { "data-key": "settings" } })),
    h("div", { class: "launch-intro" }, h("h2", null, "무엇을 열까요?"),
      h("p", { class: "help" }, "한 곳만 열거나 여러 연결을 선택해 한꺼번에 열 수 있습니다.")),
    h("div", { class: "card launch-list", "data-scroll": "connections" }, all.map(row),
      btn("서버 연결 추가", () => edit(null), { kind: "quiet", glyph: "plus", attrs: { "data-key": "add" } })),
    h("div", { class: "launch-foot" },
      h("label", { class: "check" }, remember, h("span", null, "다음에도 선택한 것을 바로 열기")),
      btn(picked.size ? `선택한 ${picked.size}곳 열기` : "선택한 연결 열기", (e) => busy(e.currentTarget, () => call("open", [...picked], state.remember).catch(show)),
        { kind: "primary", attrs: { "data-key": "open-picked", disabled: picked.size ? null : true } })));
}

const field = (label, control, help) => h("div", { class: "field" }, h("label", { for: control.id }, label), control,
  help && h("p", { class: "help" }, help));
const input = (id, value, attrs = {}) => h("input", { id, type: "text", autocomplete: "off", spellcheck: "false",
  value: value ?? "", "data-key": id, ...attrs });

function edit(conn) {
  const label = input("c-label", conn?.label, { maxlength: "60" });
  const server = input("c-host", conn?.host, { placeholder: "analysis01 또는 me@10.0.3.7" });
  const port = input("c-port", conn?.port, { inputmode: "numeric" });
  const path = input("c-askdb", conn?.askdb, { placeholder: ".local/bin/askdb" });
  const keep = h("input", { type: "checkbox", checked: conn?.keep_running === true, "data-key": "c-keep" });
  const rows = h("div", { class: "stack", role: "status" });
  const given = () => ({ id: conn?.id, label: label.value, host: server.value, port: port.value, askdb: path.value,
    keep_running: keep.checked });
  const dialog = openDialog({
    title: conn ? "연결 고치기" : "서버 연결 추가",
    body: [field("이름", label), field("서버", server, "ssh 뒤에 쓰는 이름"), field("포트", port, "비워 두면 ssh 설정대로"),
      field("서버의 askdb 위치", path),
      h("label", { class: "check" }, keep, h("span", null, "창을 닫아도 서버에서 계속 실행")),
      h("p", { class: "help" }, "비밀번호와 키는 askdb에 저장되지 않습니다. 이 PC의 ssh 설정을 그대로 씁니다."), rows],
    footer: [btn("연결 테스트", (e) => busy(e.currentTarget, async () => {
      dialog.setError(null);
      try {
        paintRows(rows, await call("test", given()));
      } catch (error) {
        dialog.setError(error);
      }
    }), { attrs: { "data-key": "c-test" } }),
    h("button", { type: "submit", class: "btn primary", "data-key": "c-save" }, "저장")],
    onSubmit: async () => {
      try {
        const next = await call("save", given());
        dialog.close();
        await refresh(next);
      } catch (error) {
        dialog.setError(error);
      }
    },
  });
}

function paintRows(box, result) {
  fill(box, result.rows.map((item) => callout(item.ok ? "good" : "crit", h("p", { class: "message" }, item.text))),
    result.terminal && h("div", null, btn("터미널 열기", () => call("terminal_host", result.terminal).catch(show),
      { kind: "small" })));
}

function tryOut(conn) {
  const rows = h("div", { class: "stack", role: "status" }, h("p", { class: "help" }, "확인하는 중…"));
  const dialog = openDialog({ title: `연결 테스트: ${conn.label}`, body: rows,
    footer: [btn("닫기", () => dialog.close(), { attrs: { autofocus: true } })] });
  call("test", conn).then((result) => paintRows(rows, result), (error) => dialog.setError(error));
}

async function remove(conn) {
  const yes = await confirmDialog({ title: "연결 지우기", ok: "지우기", danger: true,
    text: `${conn.label} 연결을 지웁니다. 서버의 자료는 그대로 남습니다.` });
  if (yes) await call("remove", conn.id).then(refresh, show);
}

function settings() {
  const change = (values) => call("settings", values).then((next) => { state = next; paint(); });
  const ask = switchControl({ label: "시작할 때 물어보기", checked: state.settings.ask_at_start, key: "s-ask",
    onchange: (on) => change({ ask_at_start: on }) });
  const login = switchControl({ label: "로그인할 때 askdb 시작", checked: state.settings.login_start, key: "s-login",
    disabled: !state.settings.login_available, onchange: (on) => change({ login_start: on }) });
  const dialog = openDialog({
    title: "설정",
    body: [ask, login, !state.settings.login_available
      && h("p", { class: "help" }, "로그인할 때 시작은 설치한 앱에서만 켤 수 있습니다."),
    field("이 PC의 저장 위치", input("s-data", state.data_path, { readonly: true }),
      "이 PC에서 사용하는 모든 프로젝트에 적용됩니다."), storageButton("settings-storage")],
    footer: [btn("닫기", () => dialog.close(), { attrs: { autofocus: true } })],
  });
}

async function start() {
  for (let tries = 0; !host() && tries < 100; tries += 1) await new Promise((done) => setTimeout(done, 50));
  if (!host()) {
    fill(root, callout("info", h("p", null, "이 화면은 askdb 데스크톱 앱에서만 씁니다.")));
    return;
  }
  state = await call("state");
  for (const conn of state.connections) if (state.picked.includes(conn.id)) picked.add(conn.id);
  paint();
}

// the app says when something changed (a connection failed, a second start)
window.addEventListener("askdb:state", () => refresh().catch(show));
start().catch(show);
