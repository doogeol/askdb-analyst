// Both surfaces work with the same record. Its date is optional, its project and revision are not.
import { h, fill, btn, icon, openDialog, toast, viewhead, errorCallout, skeleton } from "./ui.js";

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

export function editSticky(app, project, start, item, saved) {
  const title = h("input", { name: "title", class: "input", maxlength: 120, value: item?.title || "", placeholder: "제목을 입력하세요" });
  const memo = h("textarea", { name: "memo", class: "input", rows: 5, maxlength: 1500, placeholder: "기억할 내용을 적어 두세요." }, item?.memo);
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
  const dialog = openDialog({ title: item ? "포스트잇 편집" : "포스트잇 추가", body, guard: () => !submit.disabled,
    footer: [remove, btn("취소", () => dialog.close()), submit], onSubmit: () => save(false) });
  async function save(deleting) {
    if (submit.disabled) return;
    submit.disabled = true;
    if (remove) remove.disabled = true;
    const ref = item ? { id: item.id, rev: item.rev } : {};
    const values = deleting ? { ...ref, delete: true } : { ...ref, kind: "sticky", status: done.checked ? "done" : "todo",
      title: title.value.trim() || memo.value.trim().split("\n")[0].slice(0, 60), memo: memo.value, color: paper.dataset.paper,
      pinned: pin.checked, start: day.value, end: day.value, time: clock.value };
    try {
      const data = await app.api(app.base(project) + "/calendar", "POST", values);
      dialog.close();
      toast(deleting ? "포스트잇을 삭제했습니다." : "포스트잇을 저장했습니다.");
      saved(data);
    } catch (e) { dialog.setError(e); }
    finally { submit.disabled = false; if (remove) remove.disabled = false; }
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
    h("div", { class: "sn-actions" }, small(toggle, () => change(item, { status: done ? "todo" : "done" }), "tick", { "aria-pressed": String(done) }),
      small("편집", () => show(item), "edit")));
}
function draw() {
  const term = query.trim().toLocaleLowerCase();
  const items = entries.filter(item => (!colour || colour === item.color) && (!term || (item.title + " " + item.memo).toLocaleLowerCase().includes(term))
    && (mode === "all" || (mode === "pin" && item.pinned) || (mode === "dated" && item.start)
      || (mode === "done" && item.status === "done") || (mode === "open" && item.status !== "done")));
  items.sort((a, b) => Number(b.pinned) - Number(a.pinned));
  fill(list, h("div", { class: "sn-heading" }, h("h2", null, modes[mode] + " · " + items.length),
    h("span", null, "날짜를 누르면 달력에서 열립니다.")),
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
