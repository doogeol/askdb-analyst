// "저장한 질문" (design-ask-dashboard §A3): the list above the box. One press runs a saved question in
// a new conversation, through the same two requests as a typed one.
import { h, fill, btn, icon, openMenu, openDialog, confirmDialog, iconButton, toast, busy, num, summary } from "./ui.js";

// One list for one composer. why(): why a question cannot be sent now ("" when it can).
// Returns { box, load, paint, save }.
export function create(app, { why: held }) {
let items = [], project = null, loading = 0, running = false, open = false;
const box = h("div", { class: "composer-saved", hidden: true });

const url = (id = "") => `${app.base()}/saved${id && `/${id}`}`;

// Read when the project changes and each time the view is entered (another window may have written).
async function load() {
  const id = app.state.id, turn = ++loading;
  if (!id) return;
  project = id;  // at once: a repaint while this is on its way must not ask again
  try {
    const data = await app.api(url());
    if (turn !== loading || id !== app.state.id) return;
    items = data.items;
  } catch (error) {
    if (turn !== loading || id !== app.state.id) return;
    items = [];
    if (error.code === "damaged") toast(error.message);
  }
  draw();
}

function paint() {
  if (app.state.id !== project) { items = []; open = false; draw(); load(); }
}

const lastRun = (item) => (typeof item.last_run === "string" && item.last_run
  ? `마지막 실행 ${item.last_run.slice(5, 16).replace("T", " ")}` : "아직 실행하지 않음");

function row(item) {
  const more = iconButton("more", `저장한 질문 메뉴: ${item.title}`, () => openMenu(more, [
    { label: "이름 바꾸기", icon: "edit", onSelect: () => rename(item) },
    { label: "삭제", icon: "trash", danger: true, onSelect: () => remove(item) },
  ]), { tip: "저장한 질문 메뉴" });
  more.setAttribute("aria-haspopup", "menu");
  more.setAttribute("data-key", `saved-menu-${item.id}`);
  return h("li", { class: "saved-row" },
    h("button", { type: "button", class: "saved-run", "data-key": `saved-${item.id}`, title: item.question,
      onclick: () => run(item) }, h("span", { class: "saved-name" }, item.title),
    h("span", { class: "saved-when" }, lastRun(item))), more);
}

function draw() {
  box.hidden = !items.length;
  const focused = box.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
  fill(box, items.length > 0 && h("details", { class: "saved", open, ontoggle: (e) => { open = e.currentTarget.open; } },
    summary(`저장한 질문 ${num(items.length)}개`, { "data-key": "saved-toggle" }),
    h("ul", { class: "saved-list" }, [...items].reverse().map(row))));
  if (focused) box.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

async function save(question) {
  const id = app.state.id;
  try {
    const data = await app.api(url(), "POST", { question });
    toast(data.new ? "저장한 질문에 추가했습니다" : "이미 저장한 질문입니다");
    if (id === app.state.id) await load();
  } catch (error) {
    app.fail(error);
  }
}

// A new conversation, so that nothing said before leads the answer.
async function run(item) {
  if (running) return;
  const why = held();
  if (why) { toast(why); return; }
  const id = app.state.id, base = app.base(id);
  running = true;
  let cid = null;
  try {
    cid = (await app.mutateChats(() => app.api(`${base}/chats`, "POST", { type: "chat", parent: null }))).node.id;
    await app.mutateChats(() => app.api(`${base}/chats/${cid}/ask`, "POST", { question: item.question }));
  } catch (error) {
    // A refused question leaves no empty conversation behind.
    if (cid) await app.mutateChats(() => app.api(`${base}/chats/${cid}`, "DELETE")).catch(() => {});
    app.fail(error);
    running = false;
    return;
  }
  running = false;
  open = false;
  if (id !== app.state.id) return;
  await app.api(`${base}/saved/${item.id}/ran`, "POST").catch(() => {});  // only the time of the last run
  app.openChat(cid);
  load();
}

function rename(item) {
  const field = h("input", { type: "text", class: "input", maxlength: "80", value: item.title,
    "aria-label": "저장한 질문 이름", autocomplete: "off" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "바꾸기");
  const dialog = openDialog({
    title: "이름 바꾸기",
    body: h("div", { class: "field" }, field),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const title = field.value.trim();
      if (!title) { field.focus(); return; }
      try {
        await app.api(url(item.id), "PATCH", { title });
        dialog.close();
        await load();
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
  field.focus();
  field.select();
}

async function remove(item) {
  const sure = await confirmDialog({ title: "저장한 질문 삭제", ok: "삭제", danger: true,
    text: `‘${item.title}’ 저장한 질문을 지울까요? 대화는 지워지지 않습니다.` });
  if (!sure) return;
  try {
    await app.api(url(item.id), "DELETE");
  } catch (error) {
    app.fail(error);
  }
  await load();
}

return { box, load, paint, save };
}
