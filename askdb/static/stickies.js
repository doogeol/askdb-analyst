// Both surfaces work with the same record. Its date is optional, its project and revision are not.
import { h, fill, btn, icon, toast, viewhead, errorCallout, skeleton } from "./ui.js";
import { draftDialog } from "./draftdialog.js";
import { isSheet, sheetMerges, sheetSpans } from "./wikitable.js";

const colours = { lemon: "노랑", mint: "민트", sky: "하늘", rose: "분홍", lilac: "보라" };
const modes = { all: "전체 메모", pin: "고정한 메모", open: "할 일", dated: "날짜 있는 메모", done: "완료" };
let jump;
export function takeDate() { const next = jump; jump = null; return next; }
const label = (name, field) => h("label", { class: "cal-field" }, name, field);
const small = (name, fn, glyph, attrs) => btn(name, fn, { kind: "small quiet", glyph, attrs });
function swatches(selected, change) {
  const line = h("div", { class: "sn-swatches", role: "group", "aria-label": "포스트잇 색상" });
  for (const [color, name] of Object.entries(colours)) {
    const button = h("button", { type: "button", class: "sn-swatch", title: name, "aria-label": name,
      "data-paper": color, "aria-pressed": String(selected === color), onclick: () => {
        change(color);
        for (const b of line.children) b.setAttribute("aria-pressed", String(b === button));
      } }, icon("tick"));
    line.append(button);
  }
  return line;
}

// A spreadsheet's clipboard text is tab separated, with doubled quotes and quoted multiline cells.
// Treat values as plain text throughout, including formula-like strings and leading zeroes.
function spreadsheet(text) {
  if (text.length > 240000) throw new Error("선택한 표가 큽니다. 범위를 줄여 주세요.");
  const rows = [];
  let row = [], cell = "", quoted = false;
  const input = text.replace(/\r\n?/g, "\n").replace(/\n$/, "");
  for (let i = 0; i < input.length; i++) {
    const ch = input[i];
    if (quoted && ch === '"') {
      if (input[i + 1] === '"') { cell += '"'; i++; }
      else quoted = false;
    } else if (ch === '"' && !cell && !quoted) quoted = true;
    else if (!quoted && (ch === "\t" || ch === "\n")) {
      row.push(cell);
      cell = "";
      if (ch === "\n") { rows.push(row); row = []; }
    } else cell += ch;
  }
  if (quoted) throw new Error("표의 따옴표가 닫히지 않았습니다. 셀 범위를 다시 복사해 주세요.");
  rows.push([...row, cell]);
  if (rows.length > 200 || rows.some(r => r.length > 30)) throw new Error("표는 최대 200행, 30열까지 넣을 수 있습니다.");
  const width = Math.max(...rows.map(r => r.length));
  for (const cells of rows) while (cells.length < width) cells.push("");
  return rows;
}

function tableBody(part, compact, content) {
  const rows = compact ? part.rows.slice(0, 4) : part.rows;
  const spans = sheetSpans(part.merges, rows.length, compact ? 4 : part.rows[0].length);
  return h("tbody", null, rows.map((row, r) => h("tr", null, (compact ? row.slice(0, 4) : row).map((value, c) => {
    const span = spans.get(`${r}:${c}`);
    return span === null ? null : h("td", span, content(value, r, c));
  }))));
}

// Keep the original attachment shape for plain TSV and old notes.
function setMerges(part, merges) {
  if (merges.length) part.merges = merges;
  else delete part.merges;
  return part;
}

function mediaPreview(base, part, compact = false) {
  if (part.type === "image") return h("img", {
    class: "sn-shot", src: part.id ? base + "/calendar/images/" + encodeURIComponent(part.id) : part.data,
    alt: part.name || "캡처 이미지", loading: compact ? "lazy" : "eager", decoding: "async" });
  return h("div", { class: "sn-table", tabindex: compact ? null : "0" },
    h("table", { "aria-label": "메모 표" }, tableBody(part, compact, value => value)));
}

async function capture(file) {
  if (!/^image\/(png|jpeg|webp)$/i.test(file.type) || file.size > 16 * 1024 * 1024) {
    throw new Error("16MB 이하 PNG, JPEG 또는 WebP 이미지를 선택하세요.");
  }
  const image = new Image();
  image.src = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("파일을 읽을 수 없습니다."));
    reader.readAsDataURL(file);
  });
  try { await image.decode(); } catch { throw new Error("이미지를 열 수 없습니다."); }
  const w = image.naturalWidth, hgt = image.naturalHeight;
  if (!w || !hgt || w * hgt > 40000000) throw new Error("캡처 영역을 조금 줄여 주세요.");
  const scale = Math.min(1, 4096 / Math.max(w, hgt));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(w * scale));
  canvas.height = Math.max(1, Math.round(hgt * scale));
  const context = canvas.getContext("2d");
  context.drawImage(image, 0, 0, canvas.width, canvas.height);
  let data = canvas.toDataURL("image/png");
  if (data.length > 4 * 1024 * 1024 * 4 / 3) data = canvas.toDataURL("image/webp", 0.92);
  if (!data.startsWith("data:image/") || data.length > 4 * 1024 * 1024 * 4 / 3) {
    throw new Error("저장할 이미지가 4MB를 넘습니다. 캡처 영역을 줄여 주세요.");
  }
  const name = (file.name || "캡처.png").replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_").trim().slice(0, 120);
  return { type: "image", name: !name || /^\.{1,2}$/.test(name) ? "캡처.png" : name, data };
}

function stickyMedia(base, existing, dialog, submit) {
  const parts = (existing || []).map(p => p.type === "table" ? { ...p, rows: p.rows.map(r => r.slice()) } : { ...p });
  const stack = h("div", { class: "sn-media" });
  let editing = null;
  const report = message => dialog.setError(new Error(message));
  function readCells() {
    if (!editing) return;
    for (const field of stack.querySelectorAll("textarea[data-row]")) {
      editing.rows[field.dataset.row][field.dataset.col] = field.value;
    }
  }
  function refresh() {
    fill(stack, parts.map((part, index) => {
      const table = part.type === "table", open = editing === part;
      const word = table ? `표 · ${part.rows.length}행 ${part.rows[0].length}열` : part.name;
      const resize = (row, add) => {
        readCells();
        if (row) {
          if (add) part.rows.push(Array(part.rows[0].length).fill(""));
          else part.rows.pop();
        } else {
          for (const cells of part.rows) { if (add) cells.push(""); else cells.pop(); }
        }
        if (!add && part.merges) {
          setMerges(part, part.merges.map(m => ({
            ...m, rowspan: Math.min(m.rowspan, part.rows.length - m.row),
            colspan: Math.min(m.colspan, part.rows[0].length - m.col),
          })).filter(m => m.rowspan * m.colspan > 1));
        }
        refresh();
      };
      return h("section", { class: "sn-part" },
        h("div", { class: "sn-part-head" }, h("b", null, word),
          table && small(open ? "미리 보기" : "표 편집", () => { readCells(); editing = open ? null : part; refresh(); }),
          small("빼기", () => {
            readCells();
            if (open) editing = null;
            parts.splice(index, 1);
            refresh();
          }, null, { "data-key": "sn-remove-" + index, "aria-label": word + " 빼기" })),
        !table && h("div", { class: "sn-photo" },
          h("button", { type: "button", title: "크게 보기 / 맞춰 보기", "aria-label": "이미지 확대", "aria-pressed": "false",
            onclick: e => {
              const button = e.currentTarget;
              button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") !== "true"));
            } }, mediaPreview(base, part))),
        table && !open && mediaPreview(base, part),
        open && h("div", { class: "sn-table" }, h("table", { "aria-label": "표 편집" },
          tableBody(part, false, (cell, r, c) =>
            h("textarea", { class: "input", rows: 1, maxlength: 2000, "aria-label": `${r+1}행 ${c+1}열`,
              "data-key": `sn-cell-${r}-${c}`, "data-row": r, "data-col": c }, cell)))),
        open && h("div", { class: "sn-part-head" },
          part.merges?.length && small("병합 모두 해제", () => { readCells(); delete part.merges; refresh(); }),
          small("행 추가", () => resize(true, true), null, { disabled: part.rows.length >= 200 }),
          small("열 추가", () => resize(false, true), null, { disabled: part.rows[0].length >= 30 }),
          small("끝 행 빼기", () => resize(true, false), null, { disabled: part.rows.length <= 1 }),
          small("끝 열 빼기", () => resize(false, false), null, { disabled: part.rows[0].length <= 1 })));
    }));
  }
  function add(part, edit = false) {
    if (parts.length >= 6) { report("이미지와 표를 합쳐 6개까지 넣을 수 있습니다."); return; }
    dialog.setError(null);
    readCells();
    parts.push(part);
    editing = edit ? part : null;
    refresh();
    stack.lastElementChild?.scrollIntoView({ block: "nearest" });
    if (edit) stack.querySelector("textarea")?.focus();
  }
  async function images(files) {
    if (submit.disabled) return;
    if (files.length + parts.length > 6) return report("이미지와 표를 합쳐 6개까지 넣을 수 있습니다.");
    submit.disabled = dialog.form.inert = true;
    try {
      for (const file of files) add(await capture(file));
    } catch (e) { dialog.setError(e); }
    finally { submit.disabled = dialog.form.inert = false; }
  }
  const picker = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", hidden: true, multiple: true,
    onchange: () => { images([...picker.files]); picker.value = ""; } });
  const controls = h("div", { class: "sn-part-head" }, picker,
    small("이미지 추가", () => picker.click(), "image", { "data-key": "sn-image-add" }),
    small("표 추가", () => add({ type: "table", rows: [["", ""], ["", ""]] }, true), "plus", { "data-key": "sn-table-add" }));
  dialog.form.addEventListener("paste", event => {
    const data = event.clipboardData;
    if (!data || submit.disabled) return;
    const text = data.getData("text/plain");
    // Excel may also put a screenshot on the clipboard. Prefer the cells.
    if (text.includes("\t") || isSheet(text, data.getData("text/html"))) {
      event.preventDefault();
      try {
        const rows = spreadsheet(text), merges = sheetMerges(data.getData("text/html"), rows);
        const target = event.target;
        const inCell = editing && target.hasAttribute("data-row");
        readCells();
        const count = cells => cells.flat().reduce((n, cell) => n + [...cell].length, 0);
        const used = parts.reduce((n, p) => n + (p.type === "table" && !(inCell && p === editing) ? count(p.rows) : 0), 0);
        const fits = cells => used + count(cells) <= 100000;
        const tooLong = "한 메모의 표는 모두 합쳐 10만 자까지 넣을 수 있습니다.";
        if (rows.some(row => row.some(cell => [...cell].length > 2000 || cell.includes("\0")))) {
          return report("표의 셀 한 칸은 최대 2,000자입니다. 내용을 줄여 주세요.");
        }
        if (inCell) {
          const top = Number(target.dataset.row), left = Number(target.dataset.col);
          const width = Math.max(left + rows[0].length, editing.rows[0].length);
          if (top + rows.length > 200 || width > 30) return report("표는 최대 200행, 30열까지 넣을 수 있습니다.");
          const next = editing.rows.map(row => row.slice());
          while (next.length < top + rows.length) next.push([]);
          for (const cells of next) while (cells.length < width) cells.push("");
          rows.forEach((row, n) => row.forEach((value, k) => { next[top + n][left + k] = value; }));
          if (!fits(next)) return report(tooLong);
          dialog.setError(null);
          // A paste replaces only intersecting merges. The rest of the sheet is untouched.
          const intact = (editing.merges || []).filter(m => m.row + m.rowspan <= top || m.col + m.colspan <= left
            || m.row >= top + rows.length || m.col >= left + rows[0].length);
          editing.rows = next;
          setMerges(editing, intact.concat(merges.map(m => ({ ...m, row: m.row + top, col: m.col + left }))));
          refresh();
          stack.querySelector(`[data-row="${top}"][data-col="${left}"]`)?.focus();
        } else if (fits(rows)) add(setMerges({ type: "table", rows }, merges));
        else report(tooLong);
      } catch (e) { dialog.setError(e); }
    } else if (data.files.length) {
      event.preventDefault();
      images([...data.files]);
    }
  });
  refresh();
  return { nodes: [controls, h("p", { class: "help" }, "캡처한 이미지나 Excel에서 복사한 셀을 여기에 붙여넣으세요."), stack],
    values: () => { readCells(); return parts; } };
}

export function editSticky(app, project, start, item, saved) {
  const title = h("input", { name: "title", class: "input", maxlength: 120, value: item?.title || "", placeholder: "제목을 입력하세요" });
  const memo = h("textarea", { name: "memo", class: "input", rows: 3, maxlength: 1500, placeholder: "기억할 내용을 적어 두세요." }, item?.memo);
  const day = h("input", { name: "start", class: "input", type: "date", min: "1900-01-01", max: "2100-12-31", value: start });
  const clock = h("input", { name: "time", class: "input", type: "time", disabled: !start, value: item?.time || "" });
  day.onchange = () => { clock.disabled = !day.value; if (!day.value) clock.value = ""; };
  const pin = h("input", { type: "checkbox", name: "pinned", checked: item?.pinned });
  const done = h("input", { type: "checkbox", name: "done", checked: item?.status === "done" });
  const paper = h("div", { class: "sn-editor", "data-paper": item?.color || "lemon" }, label("제목", title), label("메모", memo));
  const choose = swatches(paper.dataset.paper, value => { paper.dataset.paper = value; });
  const clear = small("날짜 해제", () => { day.value = ""; day.onchange(); });
  const msg = h("p", { hidden: true, role: "alert" }, "달력과 보드에서 함께 지워집니다. 삭제 확인을 누르세요.");
  const remove = item && btn("삭제", () => {
    if (!msg.hidden) return save(true);
    msg.hidden = false;
    remove.textContent = "삭제 확인";
  }, { kind: "quiet danger" });
  const submit = h("button", { type: "submit", class: "btn primary", "data-key": "sn-save" }, "저장");
  const body = h("div", { class: "cal-form" }, h("p", { class: "help" }, app.projectName(project) + " · 날짜가 있으면 달력에도 표시됩니다."),
    paper, choose, h("div", { class: "cal-line" }, label("날짜", day), label("시작 시간", clock), clear),
    h("div", { class: "cal-line" }, h("label", null, pin, " 상단 고정"), h("label", null, done, " 완료")), msg);
  const snapshot = () => JSON.stringify([title.value, memo.value, day.value, clock.value, pin.checked,
    done.checked, paper.dataset.paper, media.values().map(part => part.type === "image" ? part.id : [part.rows, part.merges])]);
  const dialog = draftDialog({ wide: true, title: item ? "포스트잇 편집" : "포스트잇 추가", body,
    action: remove, submit, save: () => save(false), changed: () => snapshot() !== opened });
  const media = stickyMedia(app.base(project), item?.attachments, dialog, submit);
  paper.append(...media.nodes);
  const opened = snapshot();
  async function save(deleting) {
    if (submit.disabled) return;
    submit.disabled = dialog.form.inert = true;
    if (remove) remove.disabled = true;
    const ref = item ? { id: item.id, rev: item.rev } : {};
    const attachments = media.values();
    const suggested = attachments[0]?.name || (attachments.length ? "표 메모" : "");
    const values = deleting ? { ...ref, delete: true } : { ...ref, kind: "sticky", status: done.checked ? "done" : "todo",
      title: title.value.trim() || memo.value.trim().split("\n")[0].slice(0, 60) || suggested, attachments, memo: memo.value, color: paper.dataset.paper,
      pinned: pin.checked, start: day.value, end: day.value, time: clock.value };
    try {
      const data = await app.api(app.base(project) + "/calendar", "POST", values);
      dialog.close();
      toast(deleting ? "포스트잇을 삭제했습니다." : "포스트잇을 저장했습니다.");
      saved(data);
    } catch (e) { dialog.setError(e); }
    finally { submit.disabled = dialog.form.inert = false; if (remove) remove.disabled = false; }
  }
}

let app, list, side, home, entries, mode, colour, query, limit, turn = 0;
const show = (item = null) => {
  const id = app.state.id;
  editSticky(app, id, item?.start || "", item, saved => {
    if (id !== app.state.id || app.state.view !== "stickies") return;
    if (!saved.deleted) {
      mode = "all";
      query = colour = "";
    }
    load();
  });
};

function controls() {
  const field = h("input", { type: "search", class: "input", placeholder: "제목·메모 검색", "aria-label": "포스트잇 검색",
    value: query, oninput: () => { query = field.value; limit = 60; draw(); } });
  const filter = h("select", { class: "input", "aria-label": "색상 필터", onchange: () => { colour = filter.value; draw(); } },
    [["", "모든 색상"], ...Object.entries(colours)].map(([value, name]) => h("option", { value, selected: value === colour }, name)));
  const modesBar = h("nav", { class: "sn-modes", "aria-label": "메모 필터" }, Object.entries(modes).map(([id, name]) =>
    small(name, () => { mode = id; limit = 60; controls(); draw(); }, null, { "data-key": "sn-" + id, "aria-pressed": String(mode === id) })));
  fill(side, field, filter, modesBar);
}
async function change(item, data) {
  const id = app.state.id;
  try {
    await app.api(app.base() + "/calendar", "POST", { ...item, ...data });
    if (app.state.view === "stickies" && id === app.state.id) load();
  } catch (e) { toast(e.message); }
}

function card(item) {
  const done = item.status === "done";
  const pin = item.pinned ? "고정 해제" : "고정";
  const toggle = done ? "완료 취소" : "완료";
  const date = item.start && small(item.start + (item.time ? " " + item.time : ""), () => {
    jump = item.start;
    app.go("calendar");
  }, "calendar");
  return h("article", { class: "sn-card", "data-paper": item.color, "data-done": done, "aria-label": item.title },
    h("div", { class: "sn-top" }, date || h("span", null, "날짜 없음"),
      small(null, () => change(item, { pinned: !item.pinned }), "pin", { "aria-label": pin, title: pin, "aria-pressed": String(item.pinned) })),
    h("button", { type: "button", class: "sn-body", onclick: () => show(item), "data-key": "sn-edit-" + item.id },
      h("strong", null, item.title), item.memo && h("span", null, item.memo)),
    item.attachments?.length > 0 && h("div", { class: "sn-preview" },
      item.attachments.map(part => h("button", { type: "button", class: "sn-peek", onclick: () => show(item),
        "aria-label": (part.name || "표") + " 열기" }, mediaPreview(app.base(), part, true)))),
    h("div", { class: "sn-actions" }, small(toggle, () => change(item, { status: done ? "todo" : "done" }), "tick", { "aria-pressed": String(done) }),
      small("편집", () => show(item), "edit")));
}
function draw() {
  const term = query.trim().toLocaleLowerCase();
  const filtered = term || colour || mode !== "all";
  const clear = () => {
    query = colour = "";
    mode = "all";
    limit = 60;
    controls();
    draw();
    side.querySelector("input")?.focus({ preventScroll: true });
  };
  const items = entries.filter(item => (!colour || colour === item.color) && (!term || [item.title, item.memo, ...(item.attachments || []).map(a => a.name || a.rows.map(row => row.join(" ")).join(" "))]
      .some(value => value.toLocaleLowerCase().includes(term)))
    && (mode === "all" || (mode === "pin" && item.pinned) || (mode === "dated" && item.start)
      || (mode === "done" && item.status === "done") || (mode === "open" && item.status !== "done")));
  items.sort((a, b) => Number(b.pinned) - Number(a.pinned));
  fill(list, h("div", { class: "sn-heading" }, h("h2", null, modes[mode] + " · " + items.length),
    filtered ? small("필터 초기화", clear, null, { "data-key": "sn-reset" })
      : h("span", null, "날짜를 누르면 달력에서 열립니다.")),
    items.length ? h("div", { class: "sn-grid" }, items.slice(0, limit).map(card)) :
      h("div", { class: "sn-empty" }, h("p", null, entries.length ? "조건에 맞는 포스트잇이 없습니다." : "첫 메모를 남겨 보세요."),
        btn("포스트잇 추가", () => show(), { glyph: "plus" })),
    items.length > limit && btn("더 보기", () => { limit += 60; draw(); }));
}
async function load() {
  const token = ++turn;
  controls();
  if (!entries.length) fill(list, skeleton());
  try {
    const data = await app.api(app.base() + "/calendar?view=stickies");
    if (token !== turn) return;
    entries = data.entries;
    draw();
  } catch (e) { if (token === turn) fill(list, errorCallout(e)); }
}
function reset() {
  turn++;
  entries = [];
  query = colour = "";
  mode = "all";
  limit = 60;
  fill(list);
  fill(side);
}
export const stickies = {
  init(given) {
    app = given;
    list = h("div", { class: "sn-list" });
    side = h("div", { class: "sn-side" });
    home = h("div", { class: "sn-home" }, side);
    app.pane("stickies", side, home, { rail: false });
    document.getElementById("v-stickies").append(viewhead({ title: "포스트잇", actions: [
      small("새로 고침", load), btn("포스트잇 추가", () => show(), { kind: "small primary", glyph: "plus", attrs: { "data-key": "sn-add" } }),
    ] }), h("div", { class: "scroll sn-scroll", tabindex: "0", role: "region", "aria-label": "포스트잇 목록", "data-keyscroll": "" }, home, list));
    reset();
  },
  reset, enter: load, paint() {}, leave() { turn++; },
};
