// 저장 위치 (design docs/design-storage-location.md §2): the first-run block, the setup screen, the
// 설정 card and the dialog that points askdb at another folder. A path is only ever in a request body,
// never in a URL. Everything from the server reaches the page as text.
import { h, icon, fill, btn, busy, callout, copyButton, openDialog, skeleton, bytes, num, toast } from "./ui.js";
import { cleanTyped, displayText, pickButtons, revealButton } from "./picker.js";

const STATUS = "/api/status";
const DATA = "/api/data";
const USAGE = "/api/data?usage=1";
const CHECK = "/api/data/check";
const RECOVER = "/api/data/recover";
const MOVE = "/api/data/move";
const MOVE_CANCEL = "/api/data/move/cancel";
const BROWSE = "/api/data/browse";
const DELETE_PREVIOUS = "/api/data/previous/delete";

const BUSY = "먼저 끝내거나 중지해야 하는 작업이 있습니다.";
const REOPEN = "위치를 바꿨습니다. 화면을 다시 엽니다.";
const PINNED = "명령줄(또는 환경 변수 ASKDB_DATA_DIR)로 지정되어 여기서 바꿀 수 없습니다.";
const UNREACHABLE = "서버에 연결하지 못했습니다.";
const STUCK = "화면을 다시 열지 못했습니다. askdb가 실행 중인지 확인하고 이 페이지를 새로 고치세요.";
const KIND = { missing: "새로 만듭니다", empty: "빈 폴더입니다" };
const SETUP = {
  missing: "폴더가 없습니다. 디스크가 연결되어 있는지 확인하세요.",
  mismatch: "같은 경로에 다른 폴더가 있습니다. 다른 디스크가 연결된 것일 수 있습니다.",
  incoming: "옮기다가 끝나지 않은 폴더입니다.",
  lost: "옮긴 위치를 찾을 수 없습니다.",
};
const MOVING_TITLE = "옮기는 중입니다. 이 창과 askdb를 닫지 마세요.";
const FAILED = "옮기지 못했습니다. 원래 위치 그대로입니다.";
const STEP_NAMES = ["위치 고르기", "확인", "옮기는 중", "완료"];
const PHASES = [["복사", ["stopping", "preflight", "copying"]], ["대조", ["verifying"]], ["전환", ["switching", "done"]]];
const ENDED = ["done", "failed", "cancelled"];

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
let seq = 0;  // ids of the fields on the page

// One request. The fixed addresses above are the only ones; the body carries any path.
export async function call(url, method = "GET", body) {
  const options = { method };
  if (method !== "GET") {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body || {});
  }
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw Object.assign(new Error(UNREACHABLE), { status: 0 });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { status: response.status, code: data.code, data });
  }
  return data;
}

export const fetchStatus = () => call(STATUS);

const bootNow = () => call(STATUS).then((status) => status.data?.boot ?? null, () => null);

// After a reply of {restart: true}: the server is closing; ask every 500 ms (up to 30 s) until it is a new
// one, then load the page again. An error or a 503 meanwhile is the restart itself.
export async function waitForBoot(oldBoot) {
  const end = Date.now() + 30000;
  while (Date.now() < end) {
    await sleep(500);
    try {
      const status = await call(STATUS);
      if (status.data?.boot && status.data.boot !== oldBoot) {
        location.reload();
        return true;
      }
    } catch { /* still restarting */ }
  }
  return false;
}

// Says that the page reopens, then waits. `host` is repainted.
async function reopen(host, boot) {
  fill(host, h("p", { class: "dl-restart", role: "status" }, REOPEN));
  if (!(await waitForBoot(boot))) fill(host, callout("crit", h("p", null, STUCK)));
}

// A reply that arrives while the server restarts or has no workspace (app.js api()).
let leaving = false;

let wizardActive = false;
let moved = false, movedBoot = null;  // the wizard reached 옮겼습니다  // the wizard of this tab is moving (or has moved): it paints the progress itself

export async function unavailable(code, boot) {
  if (leaving || wizardActive) return;
  leaving = true;
  if (code === "moving") {
    movingScreen(boot);
    return;
  }
  if (code === "no_workspace") {
    const status = await fetchStatus().catch(() => null);
    if (status?.data?.setup) setupScreen(status);
    else leaving = false;
    return;
  }
  const host = h("div");
  replacePage(h("main", { class: "card dl-setup", id: "main" }, host));
  await reopen(host, boot);
}

const errorNode = (error) => (error.code === "busy"
  ? callout("warn", h("ul", null, (error.data?.activity || []).map((item) => h("li", null, item.text))), { head: BUSY })
  : callout("crit", h("p", { class: "message" }, error.message)));

// A folder askdb uses, written the way its computer writes it, with 복사 and 폴더 열기.
export const pathLine = (path, key) => h("div", { class: "dl-path" },
  h("span", { class: "mono dl-path-text", lang: "en", translate: "no" }, displayText(path)),
  copyButton(displayText(path), null, key),
  revealButton(path, { key: `${key}-open` }));

// --- the folder field and its result -----------------------------------------------------------

// A path field with its check (POST /api/data/check, purpose "use"). It checks on blur and on 확인, never per
// keystroke: each check touches the disk. `ready()` says that the folder in the field was checked, has no
// problem, and every warning that needs it is ticked.
export function folderField({ value = "", readonly = false, purpose = "use", label = "폴더 경로", onChange = () => {}, onEnter = () => {} } = {}) {
  seq += 1;
  const id = `dl-path-${seq}`;
  let report = null, checked = null, error = null, extra = null, running = false, turn = 0;
  const ticked = new Set();
  const input = h("input", { type: "text", id, value, autocomplete: "off", spellcheck: "false", readonly,
    "aria-describedby": `${id}-result`, "data-key": id });
  const status = h("div", { class: "dl-result", id: `${id}-result`, role: "status" });
  const alerts = h("div", { class: "dl-problems", role: "alert" });
  const again = btn("확인", () => check(true), { kind: "small", attrs: { "data-key": `${id}-check` } });
  const panel = h("div", { class: "dl-panel", hidden: true });
  const choose = readonly ? null : btn("폴더 선택…", () => browse(), { kind: "small", glyph: "folder-open",
    attrs: { "data-key": `${id}-pick`, "aria-expanded": "false" } });
  const node = h("div", { class: "dl-field" },
    h("div", { class: "field" }, h("label", { for: id }, label), h("div", { class: "dl-inline" }, input, again, choose)),
    panel, status, alerts);

  // 폴더 찾기…: the browser opens under the field (one dialog at a time exists, so it is not a dialog of its own).
  function closeBrowser() {
    fill(panel);
    panel.hidden = true;
    choose.setAttribute("aria-expanded", "false");
    choose.focus({ preventScroll: true });
  }
  function browse() {
    if (!panel.hidden) return closeBrowser();
    panel.hidden = false;
    choose.setAttribute("aria-expanded", "true");
    fill(panel, folderBrowser({ start: text(), close: closeBrowser, pick: (path) => {
      input.value = displayText(path);
      input.dispatchEvent(new Event("input"));  // what was checked no longer holds
      closeBrowser();
      check(true);
    } }));
  }

  const text = () => input.value.trim();
  const open = (item) => item.info !== true;
  const ready = () => !!report && checked === text() && !report.problems.length
    && report.warnings.filter(open).every((item) => ticked.has(item.code));

  function paint() {
    const good = report && !report.problems.length;
    const notes = [];
    if (running) notes.push(h("p", { class: "help" }, "확인하는 중…"));
    if (good) {
      const head = [KIND[report.kind], report.free != null && `남은 공간 ${bytes(report.free)}`].filter(Boolean).join(" · ");
      if (head) notes.push(h("p", { class: "dl-head" }, head));
      for (const item of report.warnings) {
        if (!open(item)) {
          notes.push(h("p", { class: "dl-note" }, icon("info"), h("span", null, item.text)));
          continue;
        }
        const said = `${id}-w-${item.code}`;
        notes.push(h("div", { class: "dl-warn" },
          h("p", { id: said }, icon("warn"), h("span", null, item.text)),
          h("label", { class: "check" },
            h("input", { type: "checkbox", checked: ticked.has(item.code), "aria-describedby": said, "data-key": `${id}-ok-${item.code}`,
              onchange: (e) => { if (e.target.checked) ticked.add(item.code); else ticked.delete(item.code); onChange(); } }),
            h("span", null, "알고 있습니다"))));
      }
    }
    const problems = [];
    for (const item of report?.problems || []) {
      problems.push(h("p", { class: "dl-problem" }, icon("warn"), h("span", null, item.text)));
    }
    if (report?.problems.length && report.suggestion) {
      problems.push(h("div", { class: "row" }, btn(report.suggestion, () => { input.value = report.suggestion; check(true); },
        { kind: "small dl-suggest", attrs: { "data-key": `${id}-suggest` } })));
    }
    fill(status, notes);
    fill(alerts, problems, error && callout("crit", h("p", { class: "message" }, error.message)), extra);
  }

  async function check(force = false) {
    const wanted = text();
    if (!wanted) {
      turn += 1;
      report = checked = error = extra = null;
      paint();
      onChange();
      return null;
    }
    if (!force && report && checked === wanted) return report;
    const mine = ++turn;
    extra = null;
    running = true;
    paint();
    let got = null, failed = null;
    try {
      got = await call(CHECK, "POST", { path: wanted, purpose });
    } catch (caught) {
      failed = caught;
    }
    if (mine !== turn) return null;
    running = false;
    ticked.clear();
    report = got;
    checked = got ? wanted : null;
    error = failed;
    paint();
    onChange();
    return report;
  }

  input.addEventListener("input", () => {  // what was checked no longer holds; nothing is sent
    turn += 1;
    report = checked = error = extra = null;
    running = false;
    ticked.clear();
    paint();
    onChange();
  });
  input.addEventListener("blur", () => {
    const tidy = cleanTyped(input.value);  // a pasted path: no quotes, written the way the computer writes it
    if (!readonly && tidy !== text()) { input.value = tidy; input.dispatchEvent(new Event("input")); }
    if (text() && checked !== text()) check();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    if (ready()) onEnter();
    else check(true);
  });
  paint();

  return {
    node, input, check, ready,
    ensure: () => check(),
    value: text,
    resolved: () => (report?.path && checked === text() ? report.path : text()),
    accept: () => [...ticked],
    kind: () => (report?.problems.length ? null : report?.kind),
    // A refusal that came with its own report (400 problems, 409 needs_accept) is shown as a check result.
    show(given, note) {
      turn += 1;
      report = given;
      checked = text();
      error = null;
      extra = note || null;
      running = false;
      for (const code of ticked) if (!given.warnings.some((item) => item.code === code)) ticked.delete(code);
      paint();
      onChange();
    },
    say(note) { extra = note; paint(); },
  };
}

// PUT /api/data, with the refusals that come with a report put into the field.
async function put(field, path) {
  try {
    return await call(DATA, "PUT", { path, accept: field.accept() });
  } catch (error) {
    if (error.data?.report) field.show(error.data.report);
    else field.say(errorNode(error));
    throw error;
  }
}

// --- 다른 위치 사용… ---------------------------------------------------------------------------

// The dialog of §2.4 (also 기본 위치로: `asDefault`, the field is the default path and the request says null).
// `report` is one a refusal already brought; `check` runs the check at once. The page reopens on success.
export function useDialog({ initial = "", asDefault = false, report = null, check = false, title } = {}) {
  const field = folderField({ value: initial, readonly: asDefault, onChange: sync, onEnter: () => yes.click() });
  const yes = h("button", { type: "submit", class: "btn primary", disabled: true }, "이 위치 사용");
  const dialog = openDialog({
    title: title || (asDefault ? "기본 위치로" : "다른 위치 사용"),
    body: h("div", { class: "stack" },
      h("p", { class: "help dl-intro" }, "지금 데이터는 옮기지 않습니다. 고른 폴더의 데이터(없으면 빈 상태)로 바뀝니다."),
      field.node),
    footer: [btn("취소", () => dialog.close()), yes],
    onSubmit: () => busy(yes, async () => {
      await field.ensure();
      if (!field.ready()) return;
      const boot = await bootNow();
      let reply;
      try {
        reply = await put(field, asDefault ? null : field.value());
      } catch {
        return;
      }
      dialog.form.querySelector("footer")?.remove();
      if (reply.restart) await reopen(dialog.body, boot);
      else location.reload();
    }),
  });
  function sync() {
    yes.textContent = field.kind() === "workspace" ? "이 데이터 열기" : "이 위치 사용";
    yes.disabled = !field.ready();
  }
  if (report) field.show(report);
  else if (check || asDefault) field.check();
  return dialog;
}

// --- the first run (§2.2 block 1) --------------------------------------------------------------

const fixedLocation = (status) => ["cli", "env"].includes(status?.data?.origin);

export function changeStorage(status) {
  if (fixedLocation(status)) return toast(PINNED);
  if (!status.projects.length) return useDialog({ title: "저장 위치 변경", initial: status.workspace });
  const dialog = openDialog({
    title: "저장 위치 변경",
    body: h("div", { class: "stack" },
      pathLine(status.workspace, "dl-current"),
      h("p", null, `프로젝트 ${num(status.projects.length)}개가 이 위치를 함께 사용합니다.`),
      h("div", { class: "stack" },
        btn("모든 프로젝트를 새 폴더로 옮기기", () => moveWizard(), { kind: "primary", attrs: { "data-key": "dl-move" } }),
        h("p", { class: "help" }, "모든 프로젝트와 대화, 위키를 함께 옮깁니다. 이전 위치에는 사본이 남습니다.")),
      h("div", { class: "stack" },
        btn("다른 폴더 사용하기", () => useDialog(), { attrs: { "data-key": "dl-use" } }),
        h("p", { class: "help" }, "현재 데이터는 그대로 두고 선택한 폴더를 엽니다. 빈 폴더에서는 새로 시작합니다."))),
    footer: [btn("취소", () => dialog.close())],
  });
  return dialog;
}

export function locationRow(status) {
  if (!status?.workspace) return null;
  return h("div", { class: "dl-location" },
    h("div", { class: "grow" }, h("span", { class: "help" }, "프로젝트 저장 위치"),
      h("div", { class: "dl-path-text", translate: "no", dir: "ltr" }, status.workspace)),
    fixedLocation(status) ? h("p", { class: "help" }, PINNED)
      : btn("저장 위치 변경", () => changeStorage(status), { kind: "small", glyph: "folder-open", attrs: { "data-key": "dl-change" } }));
}

// Only the first launch has the inline location choices. Keep project creation in sync with them.
export function firstRunBlock(status, onChoice = () => {}, onSaved = () => {}) {
  if (!status?.data?.first_run) return null;
  seq += 1;
  const name = `dl-where-${seq}`;
  const notes = h("div", { class: "dl-problems", role: "alert" });
  const start = h("button", { type: "submit", class: "btn primary" }, "이 위치 사용");
  const holder = h("div", { class: "dl-default" }, skeleton());
  const field = folderField({ onChange: sync, onEnter: () => start.click() });
  const other = h("div", { class: "dl-other", hidden: true }, field.node);
  const choose = (value) => h("input", { type: "radio", name, value, checked: value === "default",
    onchange: () => { other.hidden = !picked("other"); sync(); if (picked("other")) field.input.focus(); } });
  const radios = { default: choose("default"), other: choose("other") };
  const picked = (value) => radios[value].checked;
  const block = h("section", { class: "dl-first", "aria-labelledby": "dl-first-h" },
    h("h2", { id: "dl-first-h" }, "데이터를 어디에 둘까요?"),
    h("p", null, "프로젝트, 대화, 올린 파일, 위키, 백업이 이 폴더에 저장됩니다."),
    h("p", null, "AI 연결 설정과 API 키는 여기에 들어가지 않고 이 컴퓨터에만 남습니다."),
    h("form", { class: "stack", novalidate: true, onsubmit: (e) => e.preventDefault() },
      h("div", { class: "dl-choices", role: "radiogroup", "aria-labelledby": "dl-first-h" },
        h("label", { class: "dl-radio" }, radios.default, h("span", { class: "dl-radio-body" }, h("b", null, "기본 위치"), holder)),
        h("label", { class: "dl-radio" }, radios.other, h("span", { class: "dl-radio-body" }, h("b", null, "다른 폴더"))),
        other),
      notes,
      h("div", { class: "dl-actions" }, start, h("p", { class: "help" }, "나중에 설정에서 바꿀 수 있습니다."))));

  function sync() {
    onChoice(picked("other"));
    start.disabled = picked("other") && !field.ready();
    start.textContent = picked("other") && field.kind() === "workspace" ? "이 데이터 열기" : "이 위치 사용";
  }

  async function go() {
    fill(notes);
    if (picked("other")) {
      await field.ensure();
      if (!field.ready()) return;
    }
    const boot = await bootNow();
    let reply;
    try {
      reply = picked("other") ? await put(field, field.value()) : await call(DATA, "PUT", { path: null, accept: [] });
    } catch (error) {
      if (picked("default")) fill(notes, errorNode(error));
      return;
    }
    if (reply.restart) await reopen(notes, boot);
    else {  // the default stays, and the picker is not shown again: the rest of the screen goes on
      block.remove();
      onSaved();
      document.querySelector("#project-name")?.focus();
    }
  }
  start.addEventListener("click", (e) => { e.preventDefault(); busy(start, go); });

  call(DATA).then((data) => fill(holder, h("span", { class: "mono dl-path-text", lang: "en", translate: "no" }, data.default)),
    (error) => fill(holder, errorNode(error)));
  return block;
}

// --- the setup screen (§2.3) ----------------------------------------------------------------------

// Replaces the page: the other screens need a workspace.
function replacePage(main) {
  const keep = new Set(["dlg", "menu", "toasts", "tip"]);
  for (const child of [...document.body.children]) {
    if (!keep.has(child.id) && child.localName !== "svg" && child.localName !== "script") child.remove();
  }
  document.documentElement.removeAttribute("data-welcome");
  document.body.className = "solo";
  document.body.append(main);
}

export function setupScreen(status) {
  const setup = status.data.setup;
  const boot = status.data.boot;
  const sentence = setup.state === "moved" && setup.to ?`이 폴더는 ${setup.to} 로 옮겨졌습니다.`
    : SETUP[setup.state] || setup.problem || "이 위치를 열 수 없습니다.";
  const notes = h("div", { class: "dl-problems", role: "alert" });
  const wait = h("div", { class: "dl-wait" });

  const recover = (action) => (e) => busy(e.currentTarget, async () => {
    fill(notes);
    try {
      await call(RECOVER, "POST", { action });
    } catch (error) {
      fill(notes, errorNode(error));
      return;
    }
    await reopen(wait, boot);
  });

  // A folder named by the page (the one that is there, or where it went): the same check and the same
  // answer as the dialog; a refusal that needs a decision opens it.
  const openPath = (path) => (e) => busy(e.currentTarget, async () => {
    fill(notes);
    try {
      await call(DATA, "PUT", { path, accept: [] });
    } catch (error) {
      if (error.data?.report) useDialog({ initial: path, report: error.data.report });
      else fill(notes, errorNode(error));
      return;
    }
    await reopen(wait, boot);
  });

  const pinned = fixedLocation(status);  // every other way out is refused
  // An unfinished move is answered first (it outranks any setting): only its own way out, and 다시 확인.
  const pending = setup.state === "incoming" || setup.state === "lost";
  const extra = setup.state === "incoming" ? btn("취소하고 원래대로", recover("rollback"), { attrs: { "data-key": "dl-rollback" } })
    : setup.state === "lost" || (setup.state === "missing" && setup.previous)
      ? btn("이전 위치로 되돌리기", recover("revive"), { attrs: { "data-key": "dl-revive" } })
    : pinned ? null : setup.state === "mismatch" ? btn("이 폴더를 그대로 사용", openPath(setup.path), { attrs: { "data-key": "dl-keep" } })
    : setup.state === "moved" && setup.to ? btn("옮긴 위치 열기", openPath(setup.to), { attrs: { "data-key": "dl-moved" } }) : null;
  const title = h("h1", { id: "dl-setup-h", tabindex: "-1" }, "저장 위치를 열 수 없습니다");
  const main = h("main", { class: "card dl-setup", id: "main", "aria-labelledby": "dl-setup-h" },
    title,
    h("div", { class: "dl-where" }, pathLine(setup.path, "dl-setup-path"), h("p", { class: "help" }, `(${setup.how})`)),
    h("p", { class: "dl-sentence", role: "alert" }, sentence),
    pinned && h("p", { class: "dl-pinned", role: "alert" }, PINNED),
    h("div", { class: "dl-actions" },
      btn("다시 확인", recover("retry"), { kind: "primary", attrs: { "data-key": "dl-retry" } }),
      !pinned && !pending && btn("다른 위치 선택…", () => useDialog({}), { attrs: { "data-key": "dl-other" } }),
      !pinned && !pending && btn("기본 위치로 시작", recover("default"), { attrs: { "data-key": "dl-default" } }),
      extra),
    notes, wait,
    !pinned && !pending && h("p", { class: "help" }, `기본 위치로 시작해도 ${setup.path} 의 데이터는 그대로 있습니다. 다시 연결한 뒤 설정에서 돌아갈 수 있습니다.`));
  document.title = "저장 위치를 열 수 없습니다 · askdb";
  replacePage(main);
  title.focus({ preventScroll: true });
}

// --- 설정 › 저장 위치 (§2.4) ---------------------------------------------------------------------------

// Fills `card` (the element of the section) and returns {load}, which reads the place again.
// `project()` gives the address of the open project (…/api/projects/<id>) or null: with one, the line about
// the originals of folder sources has the button of 자료 폴더 다시 연결.
export function storageCard(card, project = () => null) {
  let turn = 0;
  fill(card, skeleton());

  async function load() {
    const mine = ++turn;
    let data;
    try {
      data = await call(DATA);
    } catch (error) {
      if (mine === turn) fill(card, errorNode(error), h("div", { class: "row" }, btn("다시 시도", load)));
      return;
    }
    if (mine !== turn) return;
    const usage = h("span", { class: "num" }, "계산 중…");
    paint(data, usage);
    call(USAGE).then((more) => {
      if (mine !== turn) return;
      usage.textContent = typeof more.bytes === "number" ? `${bytes(more.bytes)} 사용` : "계산하지 못했습니다";
    }, () => { if (mine === turn) usage.textContent = "계산하지 못했습니다"; });
  }

  function paint(data, usage) {
    const free = typeof data.free === "number" ? `남은 공간 ${bytes(data.free)}` : null;
    const line = h("p", { class: "dl-meta" }, data.how, " · ", `프로젝트 ${data.projects}개`, " · ", usage, free && ` · ${free}`);
    const config = h("span", { class: "mono dl-path-text", lang: "en", translate: "no" }, data.config_folder);
    const previous = typeof data.previous?.path === "string" ? data.previous.path : null;
    fill(card,
      pathLine(data.workspace, "dl-card-path"),
      line,
      (data.warnings || []).map((item) => h("p", { class: "dl-note" }, icon("warn"), h("span", null, item.text))),
      data.error && callout("crit", h("p", { class: "message" }, data.error)),
      data.pinned
        ? h("p", { class: "dl-pinned" }, PINNED)
        : h("div", { class: "row" },
          btn("다른 위치로 옮기기…", () => moveWizard(), { attrs: { "data-key": "dl-move" } }),
          btn("다른 위치 사용…", () => useDialog({}), { attrs: { "data-key": "dl-use" } }),
          data.origin !== "default" && btn("기본 위치로", () => useDialog({ asDefault: true, initial: data.default }),
            { attrs: { "data-key": "dl-use-default" } })),
      h("div", { class: "dl-outside" },
        h("h3", null, "여기에 들어가지 않는 것"),
        h("ul", null,
          h("li", null, "AI 연결 설정, API 키: 이 컴퓨터의 ", config, " (옮기지 않습니다) ",
            copyButton(data.config_folder, config, "dl-config-path")),
          h("li", null, "폴더 자료의 원본: 등록한 경로를 그대로 읽습니다 ",
            project() && btn("자료 폴더 다시 연결", () => repointDialog(project()), { kind: "small", attrs: { "data-key": "dl-repoint" } })))),
      previous && h("div", { class: "dl-previous" },
        h("p", { class: "dl-head" }, "이전 위치"),
        pathLine(previous, "dl-previous-path"),
        h("p", { class: "dl-meta" }, [typeof data.previous.bytes === "number" && bytes(data.previous.bytes),
          dayOf(data.previous.at) && `${dayOf(data.previous.at)} 옮김`].filter(Boolean).join(" · ")),
        data.previous.left > 0 && h("p", { class: "dl-note" }, icon("info"),
          h("span", null, `남긴 파일 ${data.previous.left}개 (옮긴 뒤 새로 생긴 파일)`)),
        data.previous.deleting
          ? h("p", { class: "dl-restart", role: "status" }, "이전 사본을 지우는 중…")
          : h("div", { class: "row" },
            h("p", { class: "help" }, "새 위치에서 문제가 없는지 확인한 뒤 지우세요."),
            btn("이전 사본 삭제…", () => deleteDialog(data.previous, load), { attrs: { "data-key": "dl-delete-previous" } }))));
    if (data.previous?.deleting) setTimeout(() => { if (card.isConnected) load(); }, 2000);
  }

  return { load };
}

// --- 폴더 찾기… (§5) -------------------------------------------------------------------------------------

const separator = (path) => (path.includes("\\") && !path.includes("/") ? "\\" : "/");
const joined = (base, name) => (base.endsWith("/") || base.endsWith("\\") ? base + name : base + separator(base) + name);

// The parts of a path, each with the path up to it (a button each).
function crumbsOf(path) {
  const sep = separator(path);
  const unc = path.startsWith("\\\\");
  const out = [];
  let walked = sep === "/" ? "/" : unc ? "\\\\" : "";
  if (sep === "/") out.push({ label: "/", path: "/" });
  path.split(sep).filter(Boolean).forEach((part, index) => {
    walked = index === 0 && sep === "\\" ? (unc ? walked + part : `${part}\\`) : joined(walked, part);
    out.push({ label: part, path: walked });
  });
  return out;
}

// The folder list: a listbox (arrows move, Enter enters, Backspace goes up), a breadcrumb of buttons and the one
// new level. Only folders are listed; the server decides what is left out. `pick(path)` gets a path that is then
// checked like a typed one; `start` is tried first and the roots are shown if it cannot be listed.
function folderBrowser({ start = "", pick, close }) {
  seq += 1;
  const id = `dl-b-${seq}`;
  let view = null, items = [], at = 0, error = null, loading = true, turn = 0;
  const crumbs = h("nav", { class: "dl-crumbs", "aria-label": "폴더 위치" });
  const list = h("div", { class: "dl-list", role: "listbox", id: `${id}-list`, tabindex: "0", "aria-label": "폴더" });
  const notes = h("div", { class: "dl-b-notes", role: "status" });
  const fresh = h("input", { type: "text", id: `${id}-new`, autocomplete: "off", spellcheck: "false", "data-key": `${id}-new` });
  const choose = btn("이 폴더 선택", () => take(), { kind: "primary", attrs: { "data-key": `${id}-pick` } });
  choose.disabled = true;

  const enter = (item) => { if (item?.enter) go(item.path); };
  const up = () => { if (view?.path != null) go(view.parent ?? null); };

  async function go(path, fallback = true) {
    const mine = ++turn;
    loading = true;
    error = null;
    paint();
    try {
      const got = await call(BROWSE, "POST", { path });
      if (mine !== turn) return;
      view = got;
      items = got.path == null
        ? (got.roots || []).map((root) => ({ label: root.label || root.path, path: root.path, enter: true, root: true }))
        : (got.dirs || []).map((dir) => ({ label: dir.name, path: joined(got.path, dir.name), enter: dir.enter !== false }));
      at = 0;
    } catch (caught) {
      if (mine !== turn) return;
      if (path !== null && fallback && !view) return go(null, false);
      error = caught;
    }
    loading = false;
    paint();
    list.focus({ preventScroll: true });
  }

  function take() {
    if (view?.path == null) return;
    const name = fresh.value.trim();
    pick(name ? joined(view.path, name) : view.path);
  }

  function paint() {
    const here = view?.path;
    fill(crumbs,
      btn("위치 목록", () => go(null), { kind: "small quiet", attrs: { "data-key": `${id}-roots`, "aria-current": here == null ? "location" : null } }),
      here != null && crumbsOf(here).map((part, index, all) => [h("span", { "aria-hidden": "true" }, "›"),
        btn(part.label, () => go(part.path), { kind: "small quiet", attrs: { "data-key": `${id}-c-${index}`, lang: "en", translate: "no",
          "aria-current": index === all.length - 1 ? "location" : null } })]));
    list.setAttribute("aria-activedescendant", items[at] ? `${id}-o-${at}` : "");
    list.setAttribute("aria-busy", loading ? "true" : "false");
    fill(list, items.map((item, index) => h("div", { class: "dl-opt", role: "option", id: `${id}-o-${index}`,
      "aria-selected": index === at ? "true" : "false", "aria-disabled": item.enter ? null : "true",
      onclick: () => { at = index; paint(); }, ondblclick: () => enter(item) },
    h("span", { class: "dl-opt-name", lang: "en", translate: "no" }, item.label),
    item.root && item.label !== item.path && h("span", { class: "dl-opt-path mono", lang: "en", translate: "no" }, item.path),
    !item.enter && h("span", { class: "dl-opt-note" }, "(링크, 열 수 없음)"))));
    list.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
    fill(notes,
      loading && h("p", { class: "help" }, "불러오는 중…"),
      !loading && !error && view && !items.length && h("p", { class: "help" }, "하위 폴더가 없습니다."),
      view?.truncated && h("p", { class: "help" }, "폴더가 많아 앞의 500개만 보여 줍니다."),
      error && callout("crit", h("p", { class: "message" }, error.message)));
    choose.disabled = view?.path == null;
  }

  list.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End") {
      e.preventDefault();
      if (!items.length) return;
      at = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1
        : Math.max(0, Math.min(items.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)));
      paint();
    } else if (e.key === "Enter") {
      e.preventDefault();
      enter(items[at]);
    } else if (e.key === "Backspace") {
      e.preventDefault();
      up();
    }
  });
  fresh.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    take();
  });
  const node = h("div", { class: "dl-browser", role: "group", "aria-label": "폴더 찾기" },
    crumbs, list, notes,
    h("div", { class: "field" }, h("label", { for: `${id}-new` }, "새 폴더 이름 (선택)"), fresh),
    h("div", { class: "row end" }, btn("닫기", () => close(), { kind: "small", attrs: { "data-key": `${id}-close` } }), choose));
  node.addEventListener("keydown", (e) => {  // Esc closes the browser, not the dialog around it
    if (e.key !== "Escape") return;
    e.preventDefault();
    e.stopPropagation();
    close();
  });
  paint();
  go(start || null);
  return node;
}

// --- the progress of a move (the wizard's step 3 and the screen of every other tab) ------------------

function progressBlock() {
  const count = h("p", { class: "dl-count num" });
  const bar = h("progress", { max: "1", value: "0", "aria-valuemin": "0", "aria-label": "복사 진행" });
  const now = h("p", { class: "dl-current" });
  const phases = h("p", { class: "dl-phases" });
  return {
    node: h("div", { class: "dl-progress" }, count, bar, now, phases),
    paint(state) {
      const total = state.bytes || state.files || 1;
      const done = state.bytes ? state.bytes_done || 0 : state.files_done || 0;
      count.textContent = `복사 ${num(state.files_done || 0)} / ${num(state.files || 0)}개 · ${bytes(state.bytes_done || 0)} / ${bytes(state.bytes || 0)}`;
      bar.setAttribute("max", String(total));
      bar.setAttribute("value", String(Math.min(done, total)));
      bar.setAttribute("aria-valuemax", String(total));
      bar.setAttribute("aria-valuenow", String(Math.min(done, total)));
      bar.setAttribute("aria-valuetext", `${Math.floor(Math.min(done, total) * 100 / total)}%`);
      fill(now, state.current && ["지금: ", h("span", { lang: "en", translate: "no" }, state.current)]);
      const active = PHASES.findIndex(([, names]) => names.includes(state.phase));
      fill(phases, "단계: ", PHASES.map(([name], index) => [index > 0 && " → ",
        index === active
          ? h("b", { class: "dl-on", "aria-current": "step" }, `${name} (${state.phase === "done" ? "완료" : "진행 중"})`)
          : h("span", null, name)]));
    },
  };
}

// Reads GET /api/data/move every 2 s until the move ends. A server that goes away after the switch began is the
// restart itself (`restarted`).
async function follow(onState, stopped = () => false) {
  let last = null;
  for (;;) {
    if (stopped()) return null;
    try {
      const now = await call(MOVE);
      // A fresh app answers "idle": the server restarts only after the switch, so the move went through.
      if (now.phase === "idle" && last && last.phase !== "idle") return { state: { ...last, phase: "done" }, restarted: true };
      last = now;
      onState(last);
      if (ENDED.includes(last.phase) || last.phase === "idle") return { state: last };
    } catch (error) {
      if (last && (["switching", "done"].includes(last.phase) || error.code === "restarting")) return { state: last, restarted: true };
    }
    await sleep(2000);
  }
}

const leftOf = (item) => (typeof item === "string" ? item : item?.path || item?.rel || "");

function failureNodes(state) {
  const cleanup = state.cleanup;
  return [
    state.error && h("p", { class: "message" }, state.error),
    cleanup && (cleanup.ok
      ? h("p", null, "새 위치에 복사하던 파일은 지웠습니다.")
      : (cleanup.left?.length ? cleanup.left : [""]).map((item) => h("p", { class: "dl-path-text mono" },
        `지우지 못한 파일이 있습니다: ${leftOf(item)}`.trim()))),
  ];
}

// Any 503 `moving` (from any tab) or a status that says so: the page is only the progress.
export async function movingScreen(given) {
  leaving = true;
  const boot = given ?? await bootNow();
  const bar = progressBlock();
  const body = h("div", { class: "stack" });
  const title = h("h1", { id: "dl-moving-h", tabindex: "-1" }, MOVING_TITLE);
  replacePage(h("main", { class: "card dl-setup", id: "main", "aria-labelledby": "dl-moving-h" }, title, bar.node, body));
  document.title = `${MOVING_TITLE} · askdb`;
  title.focus({ preventScroll: true });
  const got = await follow((state) => { if (state.phase !== "idle") bar.paint(state); });
  const state = got.state;
  if (state.phase === "idle") {  // the app is a new one, or the move never started: the page opens again
    location.reload();
  } else if (state.phase === "done" || got.restarted) {
    await reopen(body, boot);
  } else {
    title.textContent = FAILED;
    fill(body, failureNodes(state), h("div", { class: "row" }, btn("닫기", () => location.reload(), { kind: "primary", attrs: { "data-key": "dl-moving-close" } })));
    title.focus({ preventScroll: true });
  }
}

// --- 다른 위치로 옮기기… (§4.7) ----------------------------------------------------------------------

export function moveWizard() {
  let closed = false, running = false;
  const sizeText = h("span", { class: "num" }, "계산 중…");
  const where = h("div", { class: "dl-here" }, skeleton());
  let size = null, files = null, projects = null, from = "";
  const skipBox = h("input", { type: "checkbox", "data-key": "dl-skip" });
  const field = folderField({ purpose: "move", label: "새 위치", onChange: sync, onEnter: () => next.click() });
  const stepList = h("ol", { class: "dl-steps", "aria-label": "순서" },
    STEP_NAMES.map((name, index) => h("li", null, index > 0 && h("span", { class: "dl-step-sep", "aria-hidden": "true" }, "\u2500"),
      h("span", { class: "dl-step-label" }, h("span", { class: "dl-step-no" }, String(index + 1)), ` ${name}`))));
  const stage = h("div", { class: "stack dl-stage" });
  const dialog = openDialog({ title: "다른 위치로 옮기기", wide: true, body: [stepList, stage], footer: [],
    onSubmit: () => {}, onClose: () => {
      closed = true; wizardActive = false; element.removeEventListener("cancel", onEsc);
      if (moved) waitForBoot(movedBoot);  // closed after 옮겼습니다 without 확인: the page still opens on the new place
    } });
  const element = dialog.form.closest("dialog");
  const footer = dialog.form.querySelector("footer");
  const closeX = dialog.form.querySelector("header .btn");
  const next = btn("다음", () => busy(next, async () => { await field.ensure(); if (field.ready()) confirmStep(); }),
    { kind: "primary", attrs: { "data-key": "dl-next" } });
  next.disabled = true;
  const onEsc = (e) => {
    if (!running) return;  // steps 1, 2, 4 and the failure close as a dialog does
    e.preventDefault();
    askStop();
  };
  element.addEventListener("cancel", onEsc);

  function sync() { next.disabled = !field.ready(); }

  function show(index, nodes, buttons) {
    [...stepList.children].forEach((item, at) => (at === index ? item.setAttribute("aria-current", "step") : item.removeAttribute("aria-current")));
    closeX.hidden = running;
    fill(stage, nodes);
    fill(footer, buttons);
    stage.querySelector(".dl-step-h")?.focus({ preventScroll: true });
  }
  const heading = (text) => h("h3", { class: "dl-step-h", tabindex: "-1" }, text);
  const route = (text) => h("span", { class: "mono dl-path-text", lang: "en", translate: "no" }, text);

  function chooseStep() {
    show(0, [heading("어디로 옮길까요?"), h("div", { class: "dl-here-row" }, h("b", null, "지금: "), where), field.node,
      h("label", { class: "check" }, skipBox,
        h("span", null, "받아 온 사본(저장소·웹사이트)과 분석 DB는 옮기지 않고, 새 위치에서 다시 동기화합니다 (더 빠름)"))],
    [btn("취소", () => dialog.close(), { attrs: { "data-key": "dl-wiz-cancel" } }), next]);
    sync();
  }

  function confirmStep() {
    const problem = h("div", { class: "dl-problems", role: "alert" });
    const start = btn("옮기기 시작", () => busy(start, async () => {
      fill(problem);
      const boot = await bootNow();
      let reply;
      try {
        reply = await call(MOVE, "POST", { path: field.value(), accept: field.accept(), skip_derived: skipBox.checked });
      } catch (error) {
        if (error.data?.report) {  // the folder needs another look: back to the first step with the result in it
          field.show(error.data.report);
          chooseStep();
        } else fill(problem, errorNode(error));
        return;
      }
      progressStep(reply.move, boot);
    }), { kind: "primary", attrs: { "data-key": "dl-start" } });
    const copy = size != null && files != null ? `파일 ${num(files)}개, ${bytes(size)}를 복사하고 하나씩 대조합니다.`
      : `${size != null ? `프로젝트 ${projects}개, ${bytes(size)}를` : "데이터를"} 복사하고 하나씩 대조합니다.`;
    show(1, [heading("옮기기 전에 확인하세요"),
      h("p", { class: "dl-route" }, route(from), " → ", route(field.resolved())),
      h("ul", { class: "dl-bullets" },
        h("li", null, `${copy} 예상 시간은 디스크에 따라 다릅니다.`),
        h("li", null, "옮기는 동안 질문, 동기화, 백업을 할 수 없습니다."),
        h("li", null, "원래 폴더는 지우지 않습니다. 끝난 뒤 직접 지울 수 있습니다."),
        h("li", null, "AI 연결 설정과 API 키는 옮기지 않습니다. 이 컴퓨터에서는 그대로 쓸 수 있습니다."),
        h("li", null, "옮기지 않는 것: 링크와 임시 파일은 옮기지 않습니다. 끝난 뒤 목록을 보여 드립니다."),
        skipBox.checked && h("li", null, "받아 온 사본과 분석 DB는 옮기지 않고, 새 위치에서 다시 동기화합니다.")),
      problem],
    [btn("이전", chooseStep, { attrs: { "data-key": "dl-back" } }), start]);
  }

  const ask = h("div", { class: "dl-ask" });
  function askStop() {
    fill(ask, h("p", { role: "alert" }, "옮기기를 취소할까요?"), h("div", { class: "row" },
      btn("계속 옮기기", () => { fill(ask); footer.querySelector("[data-key=dl-stop]")?.focus(); }, { attrs: { "data-key": "dl-keep-going" } }),
      btn("취소하기", () => cancel(), { kind: "danger", attrs: { "data-key": "dl-do-cancel" } })));
    ask.querySelector("[data-key=dl-keep-going]")?.focus();
  }
  async function cancel() {
    try {
      await call(MOVE_CANCEL, "POST", {});
      fill(ask);
    } catch (error) {
      fill(ask, errorNode(error));
    }
  }

  async function progressStep(first, boot) {
    running = true;
    wizardActive = true;
    const bar = progressBlock();
    bar.paint(first);
    const stop = btn("취소", askStop, { attrs: { "data-key": "dl-stop" } });
    show(2, [heading(MOVING_TITLE), bar.node, ask], [stop]);
    const got = await follow((state) => {
      bar.paint(state);
      stop.hidden = state.phase === "switching" || state.phase === "done";
    }, () => closed);
    if (!got) return;
    running = false;
    const state = got.state;
    if (state.phase === "done" || got.restarted) doneStep(state, boot);
    else failedStep(state);
  }

  function failedStep(state) {
    wizardActive = false;
    show(2, [heading(FAILED), failureNodes(state)], [btn("닫기", () => dialog.close(), { kind: "primary", attrs: { "data-key": "dl-failed-close" } })]);
  }

  function doneStep(state, boot) {
    moved = true;
    movedBoot = boot;
    const report = state.report || {};
    const skipped = report.skipped || [];
    const links = skipped.filter((item) => item.why === "link");
    const WHY = { link: "링크", leftover: "임시 파일", derived: "다시 받을 사본", special: "특수 파일" };
    // The last state read may be from before the verify (the app restarts right after the switch).
    const copied = report.copied || state.files || null;
    show(3, [heading("옮겼습니다"),
      h("div", { class: "dl-here-row" }, h("b", null, "새 위치: "), pathLine(state.to || field.resolved(), "dl-done-path")),
      h("ul", { class: "dl-bullets" },
        copied != null && h("li", null, `파일 ${num(copied)}개를 대조했습니다.`),
        skipped.length > 0 && h("li", null, links.length === skipped.length
          ? `옮기지 않은 것: 링크 ${num(links.length)}개` : `옮기지 않은 것: ${num(skipped.length)}개 (링크 ${num(links.length)}개)`,
          h("details", { class: "dl-skipped" }, h("summary", null, "보기"),
            h("ul", null, skipped.map((item) => h("li", { class: "dl-path-text mono", lang: "en", translate: "no" },
              `${item.rel}${item.why ? ` (${WHY[item.why] || item.why})` : ""}`))))),
        (report.warnings || []).map((item) => h("li", null, typeof item === "string" ? item : item?.text || "")),
        h("li", null, `이전 폴더는 그대로 있습니다: ${state.from || from}  — 새 위치에서 확인한 뒤 설정에서 지울 수 있습니다.`),
        h("li", null, "OpenCode에 이 프로젝트를 직접 연결해 두었다면 다시 연결하세요 (설정 › OpenCode에서 직접 쓰기)."),
        h("li", null, "바로가기나 스크립트에 폴더를 적어 두었다면 새 위치로 바꾸세요."))],
    [btn("확인", async () => {
      fill(footer);
      fill(dialog.body, h("p", { class: "dl-restart", role: "status" }, REOPEN));
      if (!(await waitForBoot(boot))) fill(dialog.body, callout("crit", h("p", null, STUCK)));
    }, { kind: "primary", attrs: { "data-key": "dl-done" } })]);
  }

  call(DATA).then((data) => {
    projects = data.projects;
    from = data.workspace;
    fill(where, pathLine(data.workspace, "dl-wiz-here"), h("p", { class: "dl-meta" }, `프로젝트 ${data.projects}개`, " · ", sizeText));
  }, (error) => fill(where, errorNode(error)));
  call(USAGE).then((more) => {
    if (typeof more.bytes === "number") size = more.bytes;
    if (typeof more.files === "number") files = more.files;
    sizeText.textContent = size != null ? bytes(size) : "계산하지 못했습니다";
  }, () => { sizeText.textContent = "계산하지 못했습니다"; });
  chooseStep();
  return dialog;
}

// --- 이전 사본 삭제… (§4.8) ----------------------------------------------------------------------------

const folderName = (path) => path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || path;

export function deleteDialog(previous, done = () => {}) {
  seq += 1;
  const name = folderName(previous.path);
  const id = `dl-del-${seq}`;
  let closed = false;
  const typed = h("input", { type: "text", id, autocomplete: "off", spellcheck: "false", "data-key": id,
    oninput: () => { go.disabled = typed.value !== name; } });
  const derived = h("input", { type: "checkbox", "data-key": `${id}-derived` });
  const go = h("button", { type: "submit", class: "btn danger", disabled: true }, "이전 사본 삭제");
  const dialog = openDialog({
    title: "이전 사본 삭제",
    body: h("div", { class: "stack" },
      h("p", null, "이전 폴더의 askdb 데이터를 지웁니다. 되돌릴 수 없습니다."),
      pathLine(previous.path, "dl-del-path"),
      h("div", { class: "field" }, h("label", { for: id }, `확인하려면 폴더 이름 "${name}" 을 입력하세요`), typed),
      h("label", { class: "check" }, derived, h("span", null, "옮기지 않은 사본(저장소·웹사이트·분석 DB)도 지우기"))),
    footer: [btn("취소", () => dialog.close()), go],
    onClose: () => { closed = true; },
    onSubmit: () => busy(go, async () => {
      if (typed.value !== name) return;
      dialog.setError(null);
      try {
        await call(DELETE_PREVIOUS, "POST", { confirm: typed.value, derived: derived.checked });
      } catch (error) {
        dialog.setError(error);
        return;
      }
      fill(dialog.body, h("p", { role: "status" }, "이전 사본을 지우는 중…"));
      fill(dialog.form.querySelector("footer"), btn("닫기", () => dialog.close()));
      let last = null;
      while (!closed) {
        await sleep(1500);
        try {
          last = await call(DATA);
        } catch {
          continue;
        }
        if (!last.previous?.deleting) break;
      }
      done();
      if (closed || !last) return;
      const rest = last.previous;
      fill(dialog.body, rest?.error ? callout("crit", h("p", { class: "message" }, rest.error)) : [
        h("p", { role: "status" }, "이전 사본을 지웠습니다."),
        rest?.left > 0 && h("p", { class: "dl-note" }, icon("info"), h("span", null, `남긴 파일 ${num(rest.left)}개 (옮긴 뒤 새로 생긴 파일)`))]);
    }),
  });
  return dialog;
}

const dayOf = (value) => {
  if (typeof value === "number") {
    const date = new Date(value < 1e12 ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? "" : date.toISOString().slice(0, 10);
  }
  return typeof value === "string" ? value.slice(0, 10) : "";
};

// --- 자료 폴더 다시 연결 (§7.3) ---------------------------------------------------------------------------

const REPOINTED = "자료 폴더를 바꿨습니다. 동기화하면 반영됩니다.";
const PREFIX_HELP = "(없는 폴더에만 적용합니다. \\ 와 / 는 알아서 맞춥니다.)";
const AFTER_SAVE = "저장한 뒤 동기화해야 새 폴더의 내용으로 바뀝니다.";

// The folder sources of a project, each with the folder it names and whether that folder is here; a row whose
// folder is missing has a field for the new one. `base` is the project's address; `done` runs after 저장.
// The prefix box fills fields (the server holds the rule: POST …/sources/paths/fill); nothing is saved before
// 저장, and the server checks each new path then (absolute, a folder that is there, allowed as a source).
export function repointDialog(base, { done = () => {} } = {}) {
  seq += 1;
  const id = `dl-rp-${seq}`, url = `${base}/sources/paths`;
  const fields = new Map();  // source name -> its input
  const note = h("p", { class: "help", role: "status" });
  const loaded = h("div", { class: "stack" }, skeleton());
  const save = h("button", { type: "submit", class: "btn primary", disabled: true }, "저장");
  const dialog = openDialog({
    title: "자료 폴더 다시 연결", wide: true,
    body: h("div", { class: "stack" }, loaded, note, h("p", { class: "help" }, AFTER_SAVE)),
    footer: [btn("취소", () => dialog.close()), save],
    onSubmit: () => busy(save, async () => {
      const map = [...fields].map(([name, input]) => ({ name, path: input.value.trim() })).filter((row) => row.path);
      if (!map.length) {
        dialog.setError(new Error("새 경로를 적은 자료가 없습니다."));
        return;
      }
      dialog.setError(null);
      try {
        await call(url, "PUT", { map });
      } catch (error) {
        dialog.setError(error);
        return;
      }
      dialog.close();
      toast(REPOINTED);
      done();
    }),
  });

  const old = h("input", { type: "text", id: `${id}-old`, autocomplete: "off", spellcheck: "false", "data-key": `${id}-old` });
  const now = h("input", { type: "text", id: `${id}-new`, autocomplete: "off", spellcheck: "false", "aria-label": "새 앞부분",
    "data-key": `${id}-new` });
  const enter = (e) => { if (e.key === "Enter") { e.preventDefault(); applyPrefix(); } };  // not 저장
  old.addEventListener("keydown", enter);
  now.addEventListener("keydown", enter);

  async function applyPrefix() {
    const from = old.value.trim(), to = now.value.trim();
    if (!from || !to) {
      note.textContent = "바꿀 앞부분과 새 앞부분을 모두 적으세요.";
      return;
    }
    let found;
    try {
      found = (await call(`${url}/fill`, "POST", { old: from, new: to })).fill;
    } catch (error) {
      dialog.setError(error);
      return;
    }
    dialog.setError(null);
    for (const row of found) {
      const input = fields.get(row.name);
      if (input) {
        input.value = row.path;
        mark(row.name, row.exists);
      }
    }
    note.textContent = found.length ? `${found.length}개의 새 경로를 채웠습니다. 저장하기 전에는 바뀌지 않습니다.` : "맞는 자료가 없습니다.";
  }

  // Whether the folder in a field is there: the server answers it (the same check as 저장), as words next to the field.
  const marks = new Map();  // source name -> its state text
  const turns = new Map();  // source name -> the last question asked (an older answer is dropped)
  const timers = new Map();
  function mark(name, exists) {
    const node = marks.get(name);
    if (node) node.textContent = exists == null ? "" : exists ? "있음" : "폴더 없음";
  }
  function verify(name) {
    const input = fields.get(name), path = input?.value.trim();
    const turn = (turns.get(name) || 0) + 1;
    turns.set(name, turn);
    if (!path) return mark(name, null);
    call(`${url}/check`, "POST", { map: [{ name, path }] }).then((reply) => {
      if (turns.get(name) === turn) mark(name, reply.map?.[0]?.exists);
    }, () => { if (turns.get(name) === turn) mark(name, null); });
  }

  // A path breaks after a separator, then anywhere only if one piece is longer than the line.
  const pieces = (path) => path.split(/(?<=[\\/])/).flatMap((piece, at) => [at > 0 && h("wbr"), piece]);

  function line(row, n) {
    const labelled = (label, ...content) => h("td", { "data-label": label }, ...content);
    let cell = h("span", { class: "help" }, "(그대로)");
    if (!row.exists) {
      const input = h("input", { type: "text", id: `${id}-${n}`, autocomplete: "off", spellcheck: "false", "aria-label": `${row.name} 새 경로`,
        "data-key": `${id}-${n}`, oninput: () => {
          clearTimeout(timers.get(row.name));
          timers.set(row.name, setTimeout(() => verify(row.name), 400));
        }, onchange: () => verify(row.name) });
      const state = h("span", { class: "dl-new-state", "aria-live": "polite" });
      fields.set(row.name, input);
      marks.set(row.name, state);
      const choose = pickButtons({ kind: "folder", key: `${id}-${n}`, title: `${row.name} 새 경로`, initial: () => input.value.trim() || row.path,
        onPick: (path) => { input.value = path; verify(row.name); } });
      cell = h("div", { class: "dl-new" }, input, choose, state);
    }
    return h("tr", null, h("th", { scope: "row" }, row.name),
      labelled("등록된 경로", h("span", { class: "mono dl-path-text", lang: "en", translate: "no", title: displayText(row.path) },
        pieces(displayText(row.path)))),
      labelled("상태", row.exists ? "있음" : "폴더 없음"), labelled("새 경로", cell));
  }

  call(url).then((view) => {
    if (!view.sources.length) {
      fill(loaded, h("p", null, "폴더로 등록한 자료가 없습니다."));
      return;
    }
    fill(loaded,
      h("div", { class: "field" }, h("label", { for: `${id}-old` }, "앞부분 한꺼번에 바꾸기"),
        h("div", { class: "dl-inline dl-prefix" }, old, h("span", { class: "dl-arrow", "aria-hidden": "true" }, "→"), now,
          pickButtons({ kind: "folder", key: `${id}-new`, title: "새 앞부분", initial: () => now.value.trim(),
            onPick: (path) => { now.value = path; } }),
          btn("적용", applyPrefix, { kind: "small", attrs: { "data-key": `${id}-apply` } })),
        h("p", { class: "help" }, PREFIX_HELP)),
      h("div", { class: "dl-map-wrap" }, h("table", { class: "dl-map" },
        h("thead", null, h("tr", null, ["자료", "등록된 경로", "상태", "새 경로"].map((title) => h("th", { scope: "col" }, title)))),
        h("tbody", null, view.sources.map(line)))));
    save.disabled = false;
  }, (error) => fill(loaded, callout("crit", h("p", { class: "message" }, error.message))));
  return dialog;
}
