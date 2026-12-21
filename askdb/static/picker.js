// 무조건 다이얼로그: a folder or file is chosen in the computer's own selection window (Explorer / Finder /
// the desktop's), not typed. pickPath opens it at once; the desktop app's window asks its shell, a browser asks
// the server (POST /api/pick, which waits until the window is closed). Where no window can open (a server
// without a desktop, a remote server) the person chooses in askdb's own browser instead and is told why in one
// line: it never fails silently. Typing a path stays possible: the field is an ordinary text box.
// A path is only ever in a request body; everything from the server reaches the page as text.
import { h, icon, fill, btn, callout, copyText, toast, currentApp } from "./ui.js";
import { displayPath, guessKind, middleEllipsis } from "./paths.js";

const PICK = "/api/pick";
const PICK_CANCEL = "/api/pick/cancel";
const PICK_CHECK = "/api/pick/check";
const PICK_LIST = "/api/pick/list";
const PICK_REVEAL = "/api/pick/reveal";

export const WAITING = "선택 창이 열려 있습니다 (다른 창 뒤에 있으면 작업 표시줄을 확인하세요)";
const ALREADY = "다른 곳에서 연 선택 창이 아직 열려 있습니다. 그 창을 닫거나 [다시 띄우기]를 누르세요.";
const WHY = {
  no_dialog: "이 PC에서 선택 창을 열 수 없어 askdb 안에서 고릅니다.",
  remote: "askdb 서버가 다른 컴퓨터에 있어 선택 창 대신 askdb 안에서 서버의 폴더를 고릅니다.",
  failed: "선택 창을 열지 못해 askdb 안에서 고릅니다.",
};
const DUPLICATE = "이미 추가된 폴더입니다";
const UNREACHABLE = "서버에 연결하지 못했습니다.";
export const OUTLOOK = [{ name: "Outlook 데이터 파일", patterns: ["*.pst", "*.ost"] }];

let seq = 0;

// --- the computer the paths belong to ------------------------------------------------------------

const status = () => currentApp()?.state?.status || null;
export const isRemote = () => !!status()?.remote;

export function osInfo() {
  const os = status()?.os;
  if (os?.kind) return { kind: os.kind, sep: os.sep || (os.kind === "windows" ? "\\" : "/"), home: os.home || "" };
  const kind = guessKind(navigator.platform || "");
  return { kind, sep: kind === "windows" ? "\\" : "/", home: "" };
}

// The path as the server's computer writes it (app.displayPath).
export function displayText(path, { tilde = false } = {}) {
  const os = osInfo();
  return displayPath(path, os.kind, os.home, tilde);
}

const joined = (base, name) => {
  const sep = osInfo().kind === "windows" ? "\\" : base.includes("\\") && !base.includes("/") ? "\\" : "/";
  return base.endsWith("/") || base.endsWith("\\") ? base + name : base + sep + name;
};

// One request: the fixed addresses above are the only ones, the body carries any path.
async function request(url, method = "GET", body) {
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
  if (!response.ok) throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { status: response.status, code: data.code, data });
  return data;
}

// --- pickPath -------------------------------------------------------------------------------------

let active = null;  // the one selection that is waiting

// While the window is open: what is happening, 다시 띄우기 (close it and open it again, with the same options) and
// 취소. Placed under the field of `anchor` (inside an open dialog, where the page behind cannot be pressed).
function waitingPanel(run, anchor) {
  run.note = h("p", { class: "help pick-wait-note" });
  const panel = h("div", { class: "pick-wait", role: "status" },
    h("p", { class: "pick-wait-text" }, h("span", { class: "spin", "aria-hidden": "true" }), h("span", null, WAITING)),
    run.note,
    h("div", { class: "row" },
      btn("다시 띄우기", () => run.wake("again"), { kind: "small", attrs: { "data-key": "pick-again" } }),
      btn("취소", () => run.wake("stop"), { kind: "small quiet", attrs: { "data-key": "pick-cancel" } })));
  const host = anchor?.isConnected ? anchor.closest(".pick-field, .dl-field, .field, td") || anchor.parentElement : null;
  if (host) host.append(panel);
  else {
    panel.classList.add("pick-wait-float");
    (document.querySelector("dialog[open]") || document.body).append(panel);
  }
  return panel;
}

// What the server or the shell answered, as the paths to put in a field (the server's display form first).
const chosen = (got) => {
  const list = (got.display?.length ? got.display : got.paths) || [];
  return list.length ? list.map((path) => displayText(path)) : null;
};

// Opens the selection window at once and resolves with the chosen paths, or null (cancelled).
// kind: "folder" | "file" | "files" | "save"; filters: [{name, patterns: ["*.pst"]}]; initial: where it opens;
// anchor: the button pressed (the waiting note goes under its field); onFallback(line): replaces askdb's own
// browser where no window can open (data.js shows its folder browser under the field) and resolves like pickPath.
export async function pickPath({ kind = "folder", title = "", filters = null, initial = "", name = "", anchor = null, onFallback = null } = {}) {
  if (active) {  // a second press while one is open: the note of the first is shown again
    active.panel?.querySelector("button")?.focus();
    return null;
  }
  const run = { panel: null, note: null };
  run.arm = () => { run.word = new Promise((done) => { run.wake = done; }); };
  run.arm();
  active = run;
  const options = { kind, title, filters, initial: initial || "", name, anchor, onFallback };
  try {
    run.panel = waitingPanel(run, anchor);
    return await attempt(options, run);
  } finally {
    run.panel?.remove();
    active = null;
  }
}

async function attempt(options, run) {
  const { kind, title, filters, initial, name } = options;
  // The desktop app's window: its shell opens the window over itself. A shell that is old or refuses (a
  // connection over SSH, where the folders are on the other computer) rejects, and the server is asked instead.
  const shell = window.__askdb;
  if (typeof shell?.call === "function" && !isRemote()) {
    const asked = Promise.resolve().then(() => shell.call("pick", { kind, title, initial, filters }))
      .then((got) => ({ got }), () => ({ refused: true }));
    const first = await Promise.race([asked, run.word.then((word) => ({ word }))]);
    if (first.word === "stop") return null;  // the shell's window cannot be closed from here; its answer is dropped
    if (first.word) run.arm();  // 다시 띄우기: the server's window below
    else if (first.got?.status === "picked") return chosen(first.got);
    else if (first.got?.status === "cancelled") return null;
  }
  const body = { kind, title: title || undefined, filters: filters || undefined, initial: initial || undefined, name: name || undefined };
  for (;;) {
    fill(run.note);
    const asked = request(PICK, "POST", body).then((got) => ({ got }), (error) => ({ error }));
    let first = await Promise.race([asked, run.word.then((word) => ({ word }))]);
    if (first.error?.code === "busy") {  // one is open already (another tab, or one left behind other windows)
      fill(run.note, ALREADY);
      first = { word: await run.word };
    }
    if (first.word) {
      await request(PICK_CANCEL, "POST", {}).catch(() => null);
      await asked;  // the server answers "cancelled" for the window it closed
      run.arm();
      if (first.word === "stop") return null;
      continue;  // 다시 띄우기
    }
    if (first.error) return fallback(options, run, `${WHY.failed} (${first.error.message})`);
    const got = first.got;
    if (got.status === "picked") return chosen(got);
    if (got.status === "fallback") return fallback(options, run, WHY[got.reason] || WHY.failed);
    return null;  // cancelled
  }
}

function fallback(options, run, line) {
  run.panel?.remove();
  run.panel = null;
  if (options.onFallback) return options.onFallback(line);
  return browseDialog({ ...options, line });
}

// --- askdb's own browser (only where no selection window can open) ---------------------------------

function crumbsOf(path) {
  const windows = path.includes("\\") && !path.startsWith("/");
  const sep = windows ? "\\" : "/";
  const unc = path.startsWith("\\\\");
  const out = [];
  let walked = windows ? (unc ? "\\\\" : "") : "/";
  if (!windows) out.push({ label: "/", path: "/" });
  path.split(sep).filter(Boolean).forEach((part, index) => {
    walked = index === 0 && windows ? (unc ? walked + part : `${part}\\`) : joined(walked, part);
    out.push({ label: part, path: walked });
  });
  return out;
}

// A modal of its own over whatever is open (POST /api/pick/list). Folders enter; with a file kind the files the
// filters let through are listed too. Resolves like pickPath.
export function browseDialog({ kind = "folder", title = "", filters = null, initial = "", name = "", line = "" } = {}) {
  seq += 1;
  const id = `pk-${seq}`;
  const wantFiles = kind === "file" || kind === "files";
  let view = null, items = [], at = 0, error = null, loading = true, turn = 0;
  const picked = new Set();
  return new Promise((resolve) => {
    const dialog = h("dialog", { class: "pick-dlg", "aria-labelledby": `${id}-title` });
    const crumbs = h("nav", { class: "dl-crumbs", "aria-label": "폴더 위치" });
    const location = h("input", { type: "text", spellcheck: "false", autocomplete: "off", "aria-label": "이동할 폴더",
      "data-key": `${id}-location` });
    const goTyped = () => go(cleanTyped(location.value) || null, false);
    location.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing) return;
      event.preventDefault();
      goTyped();
    });
    const list = h("div", { class: "dl-list", role: "listbox", tabindex: "0", "aria-label": wantFiles ? "폴더와 파일" : "폴더",
      "aria-multiselectable": kind === "files" ? "true" : null });
    const notes = h("div", { class: "dl-b-notes", role: "status" });
    const fileName = kind === "save" ? h("input", { type: "text", id: `${id}-name`, value: name, autocomplete: "off", spellcheck: "false",
      "data-key": `${id}-name` }) : null;
    const choose = btn(wantFiles ? "이 파일 선택" : kind === "save" ? "여기에 저장" : "이 폴더 선택", () => take(),
      { kind: "primary", attrs: { "data-key": `${id}-pick` } });
    let done = false;
    const finish = (value) => {
      if (done) return;
      done = true;
      if (dialog.open) dialog.close();
      dialog.remove();
      resolve(value);
    };

    async function go(path, retry = true) {
      const mine = ++turn;
      loading = true;
      error = null;
      paint();
      try {
        const got = await request(PICK_LIST, "POST", { path, files: wantFiles, filters: filters || undefined });
        if (mine !== turn) return;
        view = got;
        location.value = got.display || got.path || "";
        items = got.path == null
          ? (got.roots || []).map((root) => ({ label: root.label || root.path, path: root.path, dir: true, enter: true, root: true }))
          : [...(got.dirs || []).map((dir) => ({ label: dir.name, path: joined(got.path, dir.name), dir: true, enter: dir.enter !== false })),
            ...(wantFiles ? (got.files || []).map((file) => ({ label: file.name, path: joined(got.path, file.name), dir: false })) : [])];
        at = 0;
      } catch (caught) {
        if (mine !== turn) return;
        if (path !== null && retry && !view) return go(null, false);
        error = caught;
      }
      loading = false;
      paint();
      list.focus({ preventScroll: true });
    }
    const enter = (item) => {
      if (!item) return;
      if (item.dir) { if (item.enter) go(item.path); return; }
      if (kind === "files") { if (picked.has(item.path)) picked.delete(item.path); else picked.add(item.path); paint(); return; }
      finish([displayText(item.path)]);
    };
    function take() {
      if (wantFiles) {
        const files = kind === "files" ? [...picked] : items[at] && !items[at].dir ? [items[at].path] : [];
        if (files.length) finish(files.map((path) => displayText(path)));
        return;
      }
      if (view?.path == null) return;
      if (kind === "save") {
        const named = fileName.value.trim();
        if (named) finish([displayText(joined(view.path, named))]);
        return;
      }
      finish([displayText(view.path)]);
    }
    function paint() {
      const here = view?.path;
      fill(crumbs,
        btn("위치 목록", () => go(null), { kind: "small quiet", attrs: { "data-key": `${id}-roots`, "aria-current": here == null ? "location" : null } }),
        here != null && btn("상위 폴더", () => go(view.parent ?? null), { kind: "small quiet" }),
        here != null && crumbsOf(here).map((part, index, all) => [h("span", { "aria-hidden": "true" }, "›"),
          btn(part.label, () => go(part.path), { kind: "small quiet", attrs: { "data-key": `${id}-c-${index}`, lang: "en", translate: "no",
            "aria-current": index === all.length - 1 ? "location" : null } })]));
      list.setAttribute("aria-activedescendant", items[at] ? `${id}-o-${at}` : "");
      list.setAttribute("aria-busy", loading ? "true" : "false");
      fill(list, items.map((item, index) => h("div", { class: "dl-opt", role: "option", id: `${id}-o-${index}`,
        "aria-selected": (kind === "files" && !item.dir ? picked.has(item.path) : index === at) ? "true" : "false",
        "aria-disabled": item.dir && !item.enter ? "true" : null,
        onclick: () => { at = index; if (kind === "files" && !item.dir) enter(item); else paint(); }, ondblclick: () => enter(item) },
      icon(item.dir ? "folder" : "doc", "s16"),
      h("span", { class: "dl-opt-name", lang: "en", translate: "no" }, item.label),
      item.root && item.label !== item.path && h("span", { class: "dl-opt-path mono", lang: "en", translate: "no" }, displayText(item.path)),
      item.dir && !item.enter && h("span", { class: "dl-opt-note" }, "(링크, 열 수 없음)"))));
      list.querySelector(`#${id}-o-${at}`)?.scrollIntoView({ block: "nearest" });
      fill(notes,
        loading && h("p", { class: "help" }, "불러오는 중…"),
        !loading && !error && view && !items.length && h("p", { class: "help" }, wantFiles ? "고를 수 있는 폴더나 파일이 없습니다." : "하위 폴더가 없습니다."),
        view?.truncated && h("p", { class: "help" }, "항목이 많아 앞부분만 보여 줍니다."),
        kind === "files" && picked.size > 0 && h("p", { class: "help" }, `${picked.size}개 골랐습니다.`),
        error && callout("crit", h("p", { class: "message" }, error.message)));
      choose.disabled = wantFiles ? !(kind === "files" ? picked.size : items[at] && !items[at].dir) : view?.path == null;
    }
    list.addEventListener("keydown", (e) => {
      if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) {
        e.preventDefault();
        if (!items.length) return;
        at = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1
          : Math.max(0, Math.min(items.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)));
        paint();
      } else if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        enter(items[at]);
      } else if (e.key === "Backspace") {
        e.preventDefault();
        if (view?.path != null) go(view.parent ?? null);
      }
    });
    fileName?.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); take(); } });
    dialog.addEventListener("close", () => finish(null));
    dialog.append(h("div", { class: "pick-dlg-head" },
      h("h2", { id: `${id}-title` }, title || (wantFiles ? "파일 선택" : kind === "save" ? "저장할 위치" : "폴더 선택")),
      btn(null, () => finish(null), { kind: "quiet iconbtn", glyph: "x", attrs: { "aria-label": "닫기" } })),
    h("div", { class: "pick-dlg-body" },
      line && callout("info", h("p", null, line)),
      h("div", { class: "dl-browser", role: "group", "aria-label": "askdb 안에서 고르기" }, crumbs, list, notes,
        h("div", { class: "row" }, h("div", { class: "grow" }, location), btn("경로로 이동", goTyped, { kind: "small" })),
        fileName && h("div", { class: "field" }, h("label", { for: `${id}-name` }, "파일 이름"), fileName))),
    h("div", { class: "pick-dlg-foot" }, btn("취소", () => finish(null), { attrs: { "data-key": `${id}-close` } }), choose));
    document.body.append(dialog);
    dialog.showModal();
    paint();
    go(initial || null);
  });
}

// --- buttons and the field ---------------------------------------------------------------------------

const PICK_LABEL = { folder: "폴더 선택…", file: "파일 선택…", files: "파일 선택…", save: "저장할 위치 선택…" };

// The 선택… buttons for a path box: "either" gives both. `onPick(path)` gets the first chosen path (display form);
// `initial()` names where the window opens. Each button's data-key is `${key}-pick` (`${key}-pick-file` for the
// second of "either").
export function pickButtons({ kind = "folder", key, title = "", filters = null, initial = () => "", onPick = () => {}, inApp = false } = {}) {
  const kinds = kind === "either" ? ["folder", "file"] : [kind];
  return kinds.map((each, index) => {
    const button = btn(PICK_LABEL[each], async () => {
      const path = initial();
      const slash = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
      const start = inApp && slash >= 0 && /\.(pst|ost)$/i.test(path) ? path.slice(0, slash + 1) : path;
      const options = { kind: each, title: inApp ? PICK_LABEL[each].slice(0, -1) : title,
        filters: each === "folder" ? null : filters, initial: start, anchor: button };
      const got = await (inApp ? browseDialog(options) : pickPath(options));
      if (got?.length) onPick(each === "files" ? got : got[0], got);
    }, { kind: "small", glyph: each === "folder" ? "folder-open" : "doc",
      attrs: { "data-key": index ? `${key}-pick-file` : `${key}-pick` } });
    return button;
  });
}

// A pasted path: quotes a file manager put around it go, and it is written the way the computer writes it
// (forward slashes and a trailing separator on Windows).
export const cleanTyped = (text) => {
  const bare = String(text ?? "").trim().replace(/^["']+|["']+$/g, "").trim();
  return bare && !bare.startsWith("~") ? displayText(bare) : bare;
};

// A path box with its 선택… buttons and its check (POST /api/pick/check, on a pick, on blur and on Enter; never per
// keystroke, each check touches the disk). `input` lets a screen keep the box it already has (its id becomes
// `key`). kind: "folder" | "file" | "either"; `purpose`, `project` go with the check; `check: false` skips it.
export function pathField({ kind = "folder", key, label = "", value = "", input = null, help = "", placeholder = "", filters = null,
  purpose = null, project = null, title = "", check = true, onChange = () => {}, onEnter = null, inApp = false } = {}) {
  seq += 1;
  const id = key || `pf-${seq}`;
  const box = input || h("input", { type: "text", value, autocomplete: "off", spellcheck: "false", placeholder: placeholder || null, "data-key": id });
  box.id = id;
  if (!box.getAttribute("data-key")) box.setAttribute("data-key", id);
  const describedBy = [box.getAttribute("aria-describedby"), help && `${id}-help`, `${id}-result`].filter(Boolean);
  box.setAttribute("aria-describedby", [...new Set(describedBy)].join(" "));
  const result = h("div", { class: "pick-result", id: `${id}-result`, role: "status" });
  let report = null, checked = null, turn = 0;

  const set = (path) => {
    box.value = path;
    box.dispatchEvent(new Event("input", { bubbles: true }));
    box.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const buttons = pickButtons({ kind, key: id, title: title || label, filters, initial: () => cleanTyped(box.value), inApp,
    onPick: (path) => { set(path); verify(true); } });

  function paint() {
    if (!report) return fill(result);
    const lines = [];
    for (const item of report.problems || []) lines.push(h("p", { class: "dl-problem", role: "alert" }, icon("warn"), h("span", null, item.text)));
    if (report.duplicate) lines.push(h("p", { class: "dl-problem" }, icon("warn"), h("span", null, DUPLICATE)));
    for (const item of report.warnings || []) lines.push(h("p", { class: "dl-note" }, icon("info"), h("span", null, item.text)));
    fill(result, lines);
  }
  async function verify(force = false) {
    const wanted = box.value.trim();
    if (!check || !wanted) { report = checked = null; paint(); return null; }
    if (!force && checked === wanted) return report;
    const mine = ++turn;
    let got = null;
    try {
      got = await request(PICK_CHECK, "POST", { path: wanted, want: kind === "either" ? "either" : kind === "folder" ? "folder" : "file",
        purpose: purpose || undefined, project: project || undefined });
    } catch (error) {
      got = { problems: [{ code: "error", text: error.message }], warnings: [] };
    }
    if (mine !== turn) return null;
    report = got;
    checked = wanted;
    box.setAttribute("aria-invalid", String(!!got.problems?.length));
    paint();
    onChange(report);
    return report;
  }
  box.addEventListener("input", () => {  // what was checked no longer holds; nothing is sent
    turn += 1;
    report = checked = null;
    box.removeAttribute("aria-invalid");
    paint();
  });
  box.addEventListener("blur", () => {
    const tidy = cleanTyped(box.value);
    if (tidy !== box.value.trim()) set(tidy);
    if (box.value.trim() && checked !== box.value.trim()) verify();
  });
  box.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing) return;
    e.preventDefault();
    const tidy = cleanTyped(box.value);
    if (tidy !== box.value.trim()) set(tidy);
    verify(true).then(() => { if (report && !report.problems?.length) onEnter?.(); });
  });
  const node = h("div", { class: "field pick-field" },
    label && h("label", { for: id }, label),
    h("div", { class: "dl-inline" }, box, buttons),
    help && h("p", { class: "help", id: `${id}-help` }, help),
    result);
  return { node, input: box, buttons, value: () => box.value.trim(), check: verify, report: () => report, set };
}

// --- showing a path --------------------------------------------------------------------------------

// 폴더 열기 / 파일 위치 보기: Explorer or Finder on the computer that has the path. Not offered for a remote server
// (it would open on that other computer).
export async function reveal(path, select = false) {
  try {
    await request(PICK_REVEAL, "POST", { path, select });
  } catch (error) {
    toast(error.message);
  }
}

export function revealButton(path, { select = false, key = null } = {}) {
  if (!path || isRemote()) return null;
  return btn(select ? "파일 위치 보기" : "폴더 열기", () => reveal(path, select),
    { kind: "quiet small", glyph: "folder-open", attrs: { "data-key": key } });
}

// A path in a list: written the way its computer writes it, cut in the middle when long (the whole path in
// `title`), with 경로 복사 and, with `reveal` ("folder" | "file"), 폴더 열기 / 파일 위치 보기.
export function pathText(path, { max = 64, key = null, reveal = null, copy = true } = {}) {
  const shown = displayText(path);
  const text = h("span", { class: "mono path-text", lang: "en", translate: "no", title: shown }, middleEllipsis(shown, max));
  return h("span", { class: "path-line" }, text,
    copy && btn("경로 복사", () => copyText(shown, null), { kind: "quiet small", glyph: "copy", attrs: { "data-key": key && `${key}-copy` } }),
    reveal && revealButton(path, { select: reveal === "file", key: key && `${key}-open` }));
}

// Best effort: a folder or file dropped on the page names its path only where the desktop app's webview says it
// (pywebview puts `pywebviewFullPath` on the File in some versions). Browsers never do; then null and the drop is
// an upload as before.
export function droppedPath(transfer) {
  const files = transfer?.files;
  if (!files || files.length !== 1) return null;
  const full = files[0]?.pywebviewFullPath;
  return typeof full === "string" && full.trim() ? displayText(full.trim()) : null;
}
