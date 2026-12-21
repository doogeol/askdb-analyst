// 무조건 다이얼로그: a folder or file is chosen in the computer's own selection window (Explorer / Finder /
// the desktop's), not typed. pickPath opens it at once; the desktop app's window asks its shell, a browser asks
// the server (POST /api/pick, which waits until the window is closed). Where no window can open (a server
// without a desktop, a remote server) the person chooses in askdb's own browser instead and is told why in one
// line: it never fails silently. Typing a path stays possible: the field is an ordinary text box.
// A path is only ever in a request body; everything from the server reaches the page as text.
import { h, icon, fill, btn, callout, copyText, toast, currentApp, num } from "./ui.js";
import { displayPath, guessKind, middleEllipsis } from "./paths.js";
import { bytes } from "./upload.js";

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
const lastFolder = new Map();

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
  const parts = path.split(sep).filter(Boolean);
  const out = [];
  let walked = windows ? (unc ? "\\\\" : "") : "/";
  if (!windows) out.push({ label: "/", path: "/" });
  if (unc) {
    const share = parts.splice(0, 2).join(sep);
    walked += share;
    out.push({ label: walked, path: walked });
  }
  parts.forEach((part, index) => {
    walked = index === 0 && windows && !unc ? `${part}\\` : joined(walked, part);
    out.push({ label: part, path: walked });
  });
  return out;
}

// The same app dialog works on a desktop or through a connection to another askdb server.
export function browseDialog({ kind = "folder", title = "", filters = null, initial = "", name = "", line = "" } = {}) {
  const id = "pk-" + (++seq);
  const start = initial || lastFolder.get(kind) || null;
  const wantFiles = kind === "file" || kind === "files";
  const multiple = kind === "files";
  const picked = new Set();
  const history = [];
  let position = -1, view = null, roots = [], items = [], at = -1;
  let loading = false, done = false, error = null, turn = 0, searchTimer;
  let lastQuery = "";
  const folderIcon = (row) => icon(row.group === "drive" ? "src" : row.dir ? "folder" : "doc", "s16");
  const equal = (a, b) => osInfo().kind === "windows" ? a?.toLowerCase() === b?.toLowerCase() : a === b;

  return new Promise((resolve) => {
    const dialog = h("dialog", { class: "pick-dlg", "aria-labelledby": id + "-title" });
    const list = h("div", { class: "pick-list", role: "listbox", tabindex: "0",
      "aria-label": wantFiles ? "폴더와 파일" : "폴더 목록", "aria-multiselectable": multiple ? "true" : null });
    const locations = h("nav", { class: "pick-places", "aria-label": "빠른 위치" });
    const location = h("input", { type: "text", spellcheck: "false", autocomplete: "off", "aria-label": "폴더 주소",
      placeholder: "폴더 또는 공유 경로", "data-key": `${id}-location` });
    const search = h("input", { type: "search", "aria-label": "현재 폴더에서 이름 검색", placeholder: "이름 검색",
      autocomplete: "off", spellcheck: "false", maxlength: "160", "data-key": id + "-search" });
    const hidden = h("input", { type: "checkbox", "aria-label": "숨김 항목 표시" });
    const crumbs = h("nav", { class: "pick-crumbs", "aria-label": "현재 위치" });
    const notes = h("div", { class: "pick-notes", role: "status" });
    const selection = h("output", { class: "pick-selection", "aria-live": "polite" });
    const fileName = kind === "save" ? h("input", { type: "text", id: id + "-name", value: name,
      autocomplete: "off", spellcheck: "false", "data-key": `${id}-name` }) : null;

    const navigate = (path) => load(path);
    const back = navButton("뒤로", "left", () => step(-1));
    const forward = navButton("앞으로", "right", () => step(1));
    const up = navButton("상위 폴더", "up", () => navigate(view?.parent ?? null));
    const refresh = navButton("새로 고침", "sync", () => reload());
    const goTyped = () => navigate(cleanTyped(location.value) || null);
    const more = btn("더 보기", () => load(view.path, { append: true, keepQuery: true }), { kind: "small" });
    const choose = btn(wantFiles ? "열기" : kind === "save" ? "여기에 저장" : "폴더 선택", take, { kind: "primary",
      attrs: { "data-key": id + "-pick" } });
    const close = btn("취소", () => finish(null), { attrs: { "data-key": id + "-close" } });

    function navButton(label, glyph, action) {
      return btn(null, action, { kind: "quiet iconbtn", glyph, attrs: { "aria-label": label, title: label } });
    }
    function finish(value) {
      if (done) return;
      done = true;
      turn += 1;
      clearTimeout(searchTimer);
      if (value && view?.path) lastFolder.set(kind, view.path);
      if (dialog.open) dialog.close();
      dialog.remove();
      resolve(value);
    }
    function step(direction) {
      const next = position + direction;
      if (next >= 0 && next < history.length) load(history[next], { index: next });
    }
    function reload() {
      if (view?.path != null) load(view.path, { keepQuery: true });
    }
    function rootRows() {
      return roots.map((root) => ({ ...root, label: root.label || root.path, dir: true, enter: true, root: true }));
    }
    function pageRows(got) {
      if (got.path == null) return rootRows();
      return [
        ...(got.dirs || []).map((dir) => ({ label: dir.name, path: joined(got.path, dir.name), dir: true, enter: dir.enter !== false })),
        ...(got.files || []).map((file) => ({ label: file.name, path: joined(got.path, file.name), dir: false, size: file.size })),
      ];
    }
    async function load(path, { index = null, append = false, keepQuery = false, initialLoad = false } = {}) {
      const mine = ++turn;
      clearTimeout(searchTimer);
      const query = keepQuery ? (append ? lastQuery : search.value.trim()) : "";
      loading = true;
      error = null;
      paintState();
      try {
        const got = await request(PICK_LIST, "POST", {
          path, files: wantFiles, filters: filters || undefined, query,
          offset: append ? view.next : 0, show_hidden: hidden.checked,
        });
        if (mine !== turn) return;
        view = got;
        if (got.roots) roots = got.roots;
        lastQuery = query;
        if (!append) {
          if (!keepQuery) search.value = "";
          location.value = got.display || got.path || "";
          if (index !== null) position = index;
          else if (position < 0 || !equal(history[position], got.path)) {
            history.splice(position + 1, history.length, got.path);
            position = history.length - 1;
          }
          at = -1;
          items = pageRows(got);
        } else {
          const seen = new Set(items.map((item) => item.path));
          items = [...items, ...pageRows(got).filter((item) => !seen.has(item.path))];
        }
        paintRows(append);
        paintNavigation();
      } catch (caught) {
        if (mine !== turn) return;
        if (initialLoad && path != null) return load(null);
        error = caught;
      }
      loading = false;
      paintState();
    }

    function selectedPath() {
      const item = items[at];
      if (wantFiles) return item && !item.dir ? item.path : null;
      if (kind === "save") return view?.path || null;
      return item?.dir ? (item.enter ? item.path : null) : view?.path || null;
    }
    function take() {
      if (choose.disabled) return;
      if (multiple) return finish([...picked].map((path) => displayText(path)));
      const path = selectedPath();
      if (!path) return;
      if (kind === "save") return finish([displayText(joined(path, fileName.value.trim()))]);
      finish([displayText(path)]);
    }
    function toggle(item) {
      if (picked.has(item.path)) picked.delete(item.path);
      else picked.add(item.path);
    }
    function enter(item) {
      if (loading || !item) return;
      if (item.dir) {
        if (item.enter) navigate(item.path);
      } else if (multiple) {
        toggle(item);
        paintSelection();
      } else {
        finish([displayText(item.path)]);
      }
    }
    function setActive(index, scroll = false) {
      at = index;
      paintSelection();
      if (scroll) list.children[at]?.scrollIntoView({ block: "nearest" });
    }

    function paintSelection() {
      if (items[at]) list.setAttribute("aria-activedescendant", id + "-o-" + at);
      else list.removeAttribute("aria-activedescendant");
      Array.from(list.children).forEach((row, index) => {
        const item = items[index];
        row.setAttribute("aria-selected", String(multiple && !item.dir ? picked.has(item.path) : index === at));
        row.classList.toggle("active", index === at);
      });
      const path = selectedPath();
      const label = path ? displayText(path) : wantFiles ? "파일을 선택하세요" : "폴더를 선택하세요";
      selection.textContent = multiple && picked.size ? picked.size + "개 파일 선택" : label;
      selection.title = path || "";
      choose.disabled = loading || !!error || (multiple ? !picked.size : !path || (fileName && !fileName.value.trim()));
    }

    function paintRows(keepScroll) {
      const scrollTop = keepScroll ? list.scrollTop : 0;
      fill(list, items.map((item, index) => h("div", {
        class: "pick-row", role: "option", id: id + "-o-" + index,
        "aria-disabled": item.dir && !item.enter ? "true" : null,
        onclick: () => {
          if (loading) return;
          if (multiple && !item.dir) toggle(item);
          setActive(index);
          list.focus({ preventScroll: true });
        },
        ondblclick: () => {
          if (multiple && !item.dir) return;
          enter(item);
        },
      },
      h("span", { class: "pick-row-label", title: item.root ? displayText(item.path) : item.label },
        folderIcon(item), h("span", { dir: "auto" }, item.label)),
      h("span", { class: "pick-row-kind" }, item.root && item.group === "drive" ? "드라이브"
        : item.dir && !item.enter ? "바로 가기" : item.dir ? "폴더" : "파일"),
      h("span", { class: "pick-row-size", title: item.size == null ? null : num(item.size) + " B" },
        item.size == null ? "" : bytes(item.size)))));
      list.scrollTop = scrollTop;
      paintSelection();
    }

    function paintNavigation() {
      const groups = [["quick", "빠른 이동"], ["drive", "드라이브"], ["recent", "최근 저장 위치"]];
      fill(locations,
        btn("내 PC", () => navigate(null), { kind: "quiet small", glyph: "src",
          attrs: { "aria-current": view?.path == null ? "location" : null } }),
        groups.map(([key, label]) => {
          const rows = roots.filter((root) => root.group === key);
          return rows.length > 0 && h("section", { class: "pick-place-group", "aria-label": label }, h("b", null, label),
            rows.map((root) => btn(root.label, () => navigate(root.path), { kind: "quiet small", glyph: key === "drive" ? "src" : "folder",
              attrs: { "aria-current": equal(view?.path, root.path) ? "location" : null, title: root.display } })));
        }),
        osInfo().kind === "windows" && btn("공유 경로 입력", () => { location.focus(); location.select(); },
          { kind: "quiet small", glyph: "globe", attrs: { title: "예: \\\\서버\\공유" } }));
      const parts = view?.path ? crumbsOf(view.path) : [];
      fill(crumbs, btn("내 PC", () => navigate(null), { kind: "quiet small" }),
        parts.map((part, index) => [h("span", { "aria-hidden": "true" }, "›"),
          btn(part.label, () => navigate(part.path), { kind: "quiet small",
            attrs: { "aria-current": index === parts.length - 1 ? "location" : null, title: part.path } })]));
      crumbs.scrollLeft = crumbs.scrollWidth;
    }

    function paintState() {
      back.disabled = loading || position <= 0;
      forward.disabled = loading || position >= history.length - 1;
      up.disabled = loading || view?.path == null;
      refresh.disabled = view?.path == null;
      search.disabled = view?.path == null;
      list.setAttribute("aria-busy", String(loading));
      more.hidden = view?.next == null;
      more.disabled = loading || !!error;
      const message = loading ? "불러오는 중…" : error ? error.message
        : !view ? "" : !items.length ? (lastQuery ? "검색 결과가 없습니다." : "표시할 항목이 없습니다.")
        : view.path == null ? items.length + "개 위치" : items.length + " / " + (view.total ?? items.length) + "개 항목";
      fill(notes, h("span", null, message), view?.truncated &&
        h("span", { class: "pick-warn" }, "폴더 응답이 늦습니다. 이름을 검색하거나 새로 고침하세요."));
      paintSelection();
    }

    location.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); goTyped(); }
    });
    search.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(reload, 240);
    });
    search.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); reload(); }
    });
    hidden.addEventListener("change", reload);
    list.addEventListener("keydown", (event) => {
      if (event.altKey) return;
      if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        if (!items.length) return;
        const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
          : Math.max(0, Math.min(items.length - 1, at + (event.key === "ArrowDown" ? 1 : -1)));
        setActive(next, true);
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        enter(items[at]);
      } else if (event.key === "Backspace" && view?.path != null) {
        event.preventDefault();
        navigate(view.parent);
      }
    });
    dialog.addEventListener("keydown", (event) => {
      if (event.altKey && ["ArrowLeft", "ArrowRight", "ArrowUp"].includes(event.key)) {
        event.preventDefault();
        if (event.key === "ArrowUp" && view?.path != null) navigate(view.parent);
        else if (event.key !== "ArrowUp") step(event.key === "ArrowLeft" ? -1 : 1);
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "l") {
        event.preventDefault();
        location.focus();
        location.select();
      }
    });
    fileName?.addEventListener("input", paintSelection);
    fileName?.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); take(); }
    });
    dialog.addEventListener("close", () => finish(null));

    const address = h("div", { class: "pick-address" }, location, navButton("경로로 이동", "right", goTyped));
    const toolbar = h("div", { class: "pick-toolbar" },
      h("div", { class: "pick-arrows" }, back, forward, up, refresh), address,
      h("div", { class: "pick-search" }, icon("search", "s16"), search));
    const listing = h("div", { class: "pick-listing" },
      h("div", { class: "pick-row pick-columns", "aria-hidden": "true" },
        h("span", null, "이름"), h("span", null, "종류"), h("span", null, "크기")),
      list, h("div", { class: "pick-list-status" }, notes, more));
    dialog.append(...[
      h("header", { class: "pick-dlg-head" },
        h("h2", { id: id + "-title" }, title || (wantFiles ? "파일 선택" : kind === "save" ? "저장할 위치" : "폴더 선택")),
        btn(null, () => finish(null), { kind: "quiet iconbtn", glyph: "x", attrs: { "aria-label": "닫기" } })),
      line && h("div", { class: "pick-fallback" }, callout("info", h("p", null, line))),
      toolbar,
      h("div", { class: "pick-location-bar" }, crumbs,
        h("label", { class: "pick-hidden" }, hidden, h("span", null, "숨김 항목"))),
      h("div", { class: "pick-dlg-body" }, locations, listing),
      fileName && h("div", { class: "pick-save-name" }, h("label", { for: id + "-name" }, "파일 이름"), fileName),
      h("footer", { class: "pick-dlg-foot" }, h("div", { class: "pick-picked" }, selection,
        wantFiles && filters?.length && h("span", null, filters.map((filter) => filter.patterns.join(", ")).join(" · "))),
      close, choose)].filter(Boolean));
    document.body.append(dialog);
    dialog.showModal();
    paintState();
    paintNavigation();
    if (start) {
      request(PICK_LIST, "POST", { path: null, files: wantFiles, filters: filters || undefined }).then((got) => {
        if (done) return;
        roots = got.roots || [];
        paintNavigation();
      }).catch(() => {});
    }
    load(start, { initialLoad: true });
    list.focus();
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
