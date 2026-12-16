// 대시보드 (design-ask-dashboard §B6): the cards pinned from answers, and the dialog that pins one.
// The server keeps and runs the SQL; none of it comes to this page.
import { h, fill, btn, icon, openMenu, openDialog, confirmDialog, iconButton, toast, busy, num, viewhead,
  dataTable, errorCallout, skeleton, downloadFrom } from "./ui.js";
import { timeText } from "./basis.js";
import * as reports from "./reports.js";
import * as keywords from "./keywords.js";
import * as relpics from "./relpics.js"; // relpics

const AGAIN = 3000;  // ms before a refresh that a sync put off is asked for again

let app, root, grid, note;
let data = null, error = null, asked = 0, timer = null, computing = false;
let head = null, headFor = "", actions = {};
let drawn = new Map();  // card id -> {key, element}
let seen = null;  // the warehouse time the cards were read with

export function init(given) {
  app = given;
  root = document.getElementById("v-dash");
  actions = {
    reports: btn("예약 보고서", () => reports.open(app, data?.cards || []), { glyph: "clock", attrs: { "data-key": "db-reports" } }),
    refresh: btn("새로 고침", (e) => { const button = e.currentTarget; busy(button, () => load(true)); },
      { glyph: "sync", attrs: { "data-key": "db-refresh" } }),
    export: btn("내보내기", () => exportMenu(), { glyph: "export", menu: true, attrs: { "data-key": "db-export" } }),
  };
  note = h("p", { class: "help board-note", role: "status" });
  grid = h("div", { class: "board-grid" });
  root.append(h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "대시보드 내용" },
    h("div", { class: "column board-column" }, note, grid)));
}

export function reset() {
  stop();
  asked += 1;
  data = error = seen = null;
  computing = false;
  drawn = new Map();
  head?.remove();
  head = null;
  headFor = "";
  fill(grid);
  note.textContent = "";
}

export function enter() {
  load();
}

export function leave() {
  stop();
}

function stop() {
  clearTimeout(timer);
  timer = null;
}

const url = (rest = "") => `${app.base()}/board${rest}`;

// The cards as they are, then what is out of date is computed (all of them with `force`).
async function load(force = false) {
  stop();
  const turn = ++asked, id = app.state.id;
  if (!id) return;
  seen = app.state.project?.warehouse.synced_at ?? null;
  const current = () => turn === asked && id === app.state.id;
  try {
    let found = await app.api(url());
    if (!current()) return;
    data = found;
    error = null;
    paint();
    const pending = found.cards.some((card) => card.state === "pending");
    if (!found.warehouse || !found.cards.length || !(pending || force)) return;
    computing = true;
    paint();
    found = await app.api(url("/refresh"), "POST", { force });
    if (!current()) return;
    data = found;
    computing = false;
    paint();
    // A sync or a restore is running, or the data changed under a card: asked for again shortly.
    if ((found.busy || found.cards.some((card) => card.state === "pending")) && app.state.view === "dash") {
      timer = setTimeout(() => load(force && found.busy), AGAIN);
    }
  } catch (failure) {
    if (!current()) return;
    computing = false;
    error = failure;
    paint();
  }
}

function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const next = viewhead({ title: "대시보드", actions: Object.values(actions) });
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

export function paint() {
  paintHead();
  if (data && (app.state.project?.warehouse.synced_at ?? null) !== seen) { load(); return; }
  actions.refresh.hidden = actions.export.hidden = !data?.cards.length;
  if (error) {
    drawn = new Map();
    note.textContent = "";
    fill(grid, errorCallout(error, "대시보드를 불러오지 못했습니다."),
      h("div", { class: "row" }, btn("다시 시도", () => load(), { attrs: { "data-key": "db-retry" } })));
    return;
  }
  if (!data) {
    fill(grid, skeleton());
    return;
  }
  note.textContent = !data.cards.length ? "" : !data.warehouse ? "자료를 동기화하면 카드를 계산합니다."
    : computing ? "계산 중…" : data.busy ? "동기화가 끝나면 다시 계산합니다." : "";
  if (!data.cards.length) {
    drawn = new Map();
    fill(grid, h("p", { class: "board-empty" }, "답의 차트나 표 아래 ‘대시보드에 고정’을 누르면 여기에 모입니다."));
    return;
  }
  // A card that did not change stays in the page as it is (its chart, its opened table).
  const next = new Map();
  const nodes = data.cards.map((card, index) => {
    const key = JSON.stringify([card, index === 0, index === data.cards.length - 1]);
    const held = drawn.get(card.id);
    const found = held?.key === key ? held : { key, element: cardNode(card, index) };
    next.set(card.id, found);
    return found.element;
  });
  drawn = next;
  if (nodes.length !== grid.children.length || nodes.some((node, i) => grid.children[i] !== node)) {
    const focused = grid.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
    fill(grid, nodes);
    if (focused) grid.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  }
}

function exportMenu() {
  const file = (kind) => () => downloadFrom(url(`/export.${kind}`), `dashboard.${kind}`);
  openMenu(actions.export, [
    app.hasExcel() && { label: "엑셀 (.xlsx)", icon: "down", onSelect: file("xlsx") },
    { label: "파워포인트 (.pptx)", icon: "slides", onSelect: file("pptx") },
    { label: "PDF로 저장 (인쇄)", icon: "print", onSelect: savePdf },
  ].filter(Boolean));
}

// The browser's print window: every row of every table goes on paper.
function savePdf() {
  toast("인쇄 창에서 'PDF로 저장'을 고르세요", { ms: 8000 });
  setTimeout(() => {
    const folds = [...grid.querySelectorAll(".tablecard")].map((box) => box.unfold?.());
    window.print();
    folds.forEach((fold) => fold?.());
  }, 200);
}

// --- one card -----------------------------------------------------------------------------------

const widths = new ResizeObserver((entries) => {
  for (const { target } of entries) draw(target);
});
const specs = new WeakMap();

function draw(box) {
  const width = Math.round(box.clientWidth);
  if (!width || box.dataset.width === String(width)) return;
  box.dataset.width = String(width);
  box.textContent = "";
  try {
    window.drawChart(box, document.getElementById("tip"), specs.get(box));
  } catch (failure) {
    console.error(failure);
    box.textContent = "차트를 그릴 수 없습니다.";
  }
}

function body(card) {
  if (card.view === "pictures") return relpics.boardBody(app, card); // relpics
  if (card.state === "pending") return h("p", { class: "board-wait" }, "아직 계산하지 않았습니다.");
  if (card.state === "error") return h("p", { class: "board-failed", role: "alert" }, icon("warn"), card.message);
  if (card.view === "number") {
    const value = card.number.value;
    return h("p", { class: "board-number" },
      h("strong", null, typeof value === "number" ? value.toLocaleString("ko-KR") : String(value ?? "-")),
      h("span", null, keywords.decorate(card.number.label ?? "")));  // a label in words: marks like an answer's
  }
  if (card.view === "chart" && card.chart) {
    const box = h("figure", { class: "chart" });
    specs.set(box, { ...card.chart, title: card.chart.title === card.title ? "" : card.chart.title });
    widths.observe(box);
    return h("div", { class: "figure" }, box);
  }
  if (!card.result.rows.length) return h("p", { class: "board-wait" }, "조회 결과가 없습니다.");
  return dataTable(card.result, { first: 8, key: `db-${card.id}-table`, label: `결과 표: ${card.title}`, card: false });
}

function cardNode(card, index) {
  const more = iconButton("more", `카드 메뉴: ${card.title}`, () => openMenu(more, [
    { label: "이름 바꾸기", icon: "edit", onSelect: () => rename(card) },
    { label: card.w === 2 ? "좁게" : "넓게", icon: "sidebar", onSelect: () => change(card, { w: card.w === 2 ? 1 : 2 }) },
    index > 0 && { label: "앞으로", icon: "undo", onSelect: () => move(card, -1) },
    index < data.cards.length - 1 && { label: "뒤로", icon: "redo", onSelect: () => move(card, 1) },
    { label: "원래 답 열기", icon: "chat", onSelect: () => app.openChat(card.from.chat, { entry: card.from.entry }) },
    { label: "떼기", icon: "trash", danger: true, onSelect: () => remove(card) },
  ].filter(Boolean)), { tip: "카드 메뉴" });
  more.setAttribute("aria-haspopup", "menu");
  more.setAttribute("data-key", `db-menu-${card.id}`);
  const times = card.state === "pending" || card.view === "pictures" ? ""  // relpics: no data time
    : [`자료 기준 ${card.synced_at ? timeText(card.synced_at) : "알 수 없음"}`,
      card.ran_at && `계산 ${timeText(card.ran_at)}`].filter(Boolean).join(" · ");
  // A heading and its names carry no marks (markdown.js "plain"): the words alone.
  const title = keywords.strip(card.title);
  return h("article", { class: `card board-card w${card.w === 2 ? 2 : 1}`, "aria-label": title },
    h("header", null, h("h2", { title: keywords.strip(card.question) }, title), more),
    body(card),
    times && h("p", { class: "board-times" }, times));
}

async function change(card, fields) {
  try {
    await app.api(url(`/cards/${card.id}`), "PATCH", fields);
  } catch (failure) {
    app.fail(failure);
  }
  await load();
}

async function move(card, step) {
  const order = data.cards.map((c) => c.id);
  const at = order.indexOf(card.id);
  [order[at], order[at + step]] = [order[at + step], order[at]];
  try {
    await app.api(url("/order"), "PUT", { order });
  } catch (failure) {
    app.fail(failure);
  }
  await load();
}

function rename(card) {
  const field = h("input", { type: "text", class: "input", maxlength: "80", value: card.title,
    "aria-label": "카드 이름", autocomplete: "off" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "바꾸기");
  const dialog = openDialog({
    title: "이름 바꾸기",
    body: h("div", { class: "field" }, field),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const title = field.value.trim();
      if (!title) { field.focus(); return; }
      try {
        await app.api(url(`/cards/${card.id}`), "PATCH", { title });
        dialog.close();
        await load();
      } catch (failure) {
        dialog.setError(failure);
      }
    }),
  });
  field.focus();
  field.select();
}

async function remove(card) {
  const sure = await confirmDialog({ title: "대시보드에서 떼기", ok: "떼기", danger: true,
    text: `‘${card.title}’ 카드를 뗄까요? 대화와 답은 지워지지 않습니다.` });
  if (!sure) return;
  try {
    await app.api(url(`/cards/${card.id}`), "DELETE");
  } catch (failure) {
    app.fail(failure);
  }
  await load();
}

// --- pinning an answer --------------------------------------------------------------------------

export const pinnable = (entry) => !!(entry.sql && !entry.error && entry.result?.columns?.length);

export function pin(cid, entry) {
  const { rows } = entry.result;
  const views = [entry.chart && ["chart", "차트"], ["table", "표"],
    rows.length === 1 && rows[0].some((v) => typeof v === "number") && ["number", "숫자 하나"]].filter(Boolean);
  const first = entry.chart ? "chart" : views.length > 1 && entry.result.columns.length === 1 ? "number" : "table";
  const radios = views.map(([value, label]) => h("label", { class: "check" },
    h("input", { type: "radio", name: "pin-view", value, checked: value === first }), label));
  const field = h("input", { type: "text", class: "input", maxlength: "80", "aria-label": "카드 이름",
    autocomplete: "off", placeholder: "비우면 차트 제목이나 질문으로 정합니다" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "고정");
  const base = app.base();
  const dialog = openDialog({
    title: "대시보드에 고정",
    body: [h("fieldset", null, h("legend", null, "보기"), radios), h("div", { class: "field" }, field),
      h("p", { class: "help" }, `카드는 자료가 바뀌면 다시 계산합니다(행 ${num(500)}개까지). AI는 부르지 않습니다.`)],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const view = radios.map((r) => r.querySelector("input")).find((i) => i.checked)?.value;
      try {
        await app.api(`${base}/board/cards`, "POST", { chat: cid, entry: entry.id, view, title: field.value.trim() });
        dialog.close();
        toast("대시보드에 고정했습니다", { action: { label: "대시보드 열기", onclick: () => app.go("dash") } });
      } catch (failure) {
        dialog.setError(failure);
      }
    }),
  });
}
