// 예약 보고서 (design-ask-dashboard §B7): the list with what was made, and the form. Opened from 대시보드.
import { h, fill, btn, openDialog, confirmDialog, busy, toast, summary, downloadFrom, errorCallout,
  skeleton } from "./ui.js";
import { timeText } from "./basis.js";

const DAYS = ["월", "화", "수", "목", "금", "토", "일"];
const KINDS = [["html", "HTML"], ["xlsx", "엑셀"], ["pptx", "파워포인트"]];
const ONLY_WHILE_ON = "askdb가 켜져 있을 때만 만들어집니다. 꺼져 있던 동안의 보고서는 다시 켠 뒤 가장 최근 것 한 번만 만듭니다.";

let app, cards;

export function open(given, held) {
  app = given;
  cards = held;
  list();
}

const url = (rest = "") => `${app.base()}/reports${rest}`;

const scheduleText = (item) => (item.every === "daily" ? `매일 ${item.at}` : `매주 ${DAYS[item.weekday]}요일 ${item.at}`);

async function list() {
  const base = app.base(), id = app.state.id;
  const box = h("div", { class: "report-list" }, skeleton());
  const add = btn("새 보고서", () => edit(null), { kind: "primary", glyph: "plus" });
  const dialog = openDialog({ title: "예약 보고서", wide: true,
    body: [h("p", { class: "help" }, ONLY_WHILE_ON), box], footer: [btn("닫기", () => dialog.close()), add] });
  async function load() {
    let data;
    try {
      data = await app.api(`${base}/reports`);
    } catch (error) {
      add.disabled = true;
      fill(box, errorCallout(error, "예약 보고서를 불러오지 못했습니다."));
      return;
    }
    if (id !== app.state.id || !box.isConnected) return;
    add.disabled = data.items.length >= data.max;
    fill(box, data.items.length ? data.items.map((item) => block(item, data.running.includes(item.id), load, dialog))
      : h("p", { class: "board-empty" }, "예약한 보고서가 없습니다."));
    // Opening the list is looking at it.
    const fresh = data.items.filter((item) => item.unseen);
    if (!fresh.length) return;
    await Promise.all(fresh.map((item) => app.api(`${base}/reports/${item.id}/seen`, "POST").catch(() => {})));
    await app.loadStatus().catch(() => {});
    app.paintShell();
  }
  await load();
}

function runRow(item, run) {
  const word = run.result === "ok" ? "완료" : run.result === "partial" ? "일부 실패" : "실패";
  const late = run.late ? `늦게 만듦: 예정 ${timeText(run.due)}` : null;
  const data = run.files.length ? `자료 기준 ${run.synced_at ? timeText(run.synced_at) : "알 수 없음"}` : null;
  return h("li", { class: `report-run ${run.result}` },
    h("span", { class: "report-when" }, timeText(run.at)),
    h("span", { class: "report-word" }, word),
    h("span", { class: "report-more" }, [data, late, run.reason].filter(Boolean).join(" · ")),
    h("span", { class: "row" }, KINDS.filter(([kind]) => run.files.includes(`report.${kind}`)).map(([kind, label]) =>
      btn(label, () => downloadFrom(url(`/${item.id}/runs/${run.stamp}/report.${kind}`), `report.${kind}`),
        { kind: "quiet small", glyph: "down", attrs: { "aria-label": `${timeText(run.at)} ${label} 받기` } }))));
}

function block(item, running, reload, dialog) {
  const act = async (button, call, done) => busy(button, async () => {
    try {
      const reply = await call();
      if (done) done(reply);
      await reload();
    } catch (error) {
      dialog.setError(error);
    }
  });
  const make = btn(running ? "만드는 중…" : "지금 만들기", (e) => act(e.currentTarget,
    () => app.api(url(`/${item.id}/run`), "POST"),
    ({ run }) => toast(run.result === "failed" ? `보고서를 만들지 못했습니다: ${run.reason}` : "보고서를 만들었습니다")),
  { kind: "small", attrs: { disabled: running } });
  return h("section", { class: "report-item", "aria-label": item.title },
    h("h3", null, item.title),
    h("p", { class: "help" }, [scheduleText(item), KINDS.filter(([k]) => item.formats.includes(k)).map(([, l]) => l).join(", "),
      item.paused ? "일시 중지됨" : `다음 ${timeText(item.next)}`].join(" · ")),
    h("div", { class: "row" }, make,
      btn("편집", () => edit(item), { kind: "small" }),
      btn(item.paused ? "다시 시작" : "일시 중지", (e) => act(e.currentTarget,
        () => app.api(url(`/${item.id}`), "PATCH", { paused: !item.paused })), { kind: "small" }),
      btn("삭제", () => remove(item), { kind: "small quiet" })),
    item.history.length > 0 && h("details", { open: item.unseen > 0 },
      summary(`최근 결과 ${item.history.length}개`), h("ul", { class: "report-runs" }, item.history.map((r) => runRow(item, r)))));
}

async function remove(item) {
  const sure = await confirmDialog({ title: "보고서 삭제", ok: "삭제", danger: true,
    text: `‘${item.title}’ 예약 보고서를 지울까요? 지금까지 만든 파일도 함께 지워집니다. 대시보드 카드는 그대로입니다.` });
  if (sure) {
    try {
      await app.api(url(`/${item.id}`), "DELETE");
    } catch (error) {
      app.fail(error);
    }
  }
  list();
}

const check = (type, name, value, label, checked) => h("label", { class: "check" },
  h("input", { type, name, value, checked }), label);

function edit(item) {
  const title = h("input", { type: "text", class: "input", maxlength: "80", value: item?.title || "", autocomplete: "off" });
  const every = h("select", null, h("option", { value: "daily" }, "매일"), h("option", { value: "weekly" }, "매주"));
  every.value = item?.every || "daily";
  const weekday = h("select", null, DAYS.map((d, i) => h("option", { value: String(i) }, `${d}요일`)));
  weekday.value = String(item?.weekday ?? 0);
  const dayField = h("label", { class: "field" }, h("span", { class: "label" }, "요일"), weekday);
  const showDay = () => { dayField.hidden = every.value !== "weekly"; };
  every.addEventListener("change", showDay);
  showDay();
  const at = h("input", { type: "time", class: "input", value: item?.at || "09:00", required: true });
  const chosen = item && item.cards !== "all" ? item.cards : null;
  const which = [check("radio", "report-cards", "all", "대시보드의 모든 카드", !chosen),
    check("radio", "report-cards", "pick", "고르기", !!chosen)];
  const boxes = cards.map((card) => check("checkbox", "report-card", card.id, card.title, !chosen || chosen.includes(card.id)));
  const picked = h("div", { class: "report-pick" }, boxes);
  const input = (label) => label.querySelector("input");
  const showPick = () => { picked.hidden = !input(which[1]).checked; };
  which.forEach((label) => input(label).addEventListener("change", showPick));
  showPick();
  const formats = KINDS.map(([kind, label]) => check("checkbox", "report-format", kind, label,
    item ? item.formats.includes(kind) : kind === "html"));
  const field = (label, control) => h("label", { class: "field" }, h("span", { class: "label" }, label), control);
  const ok = h("button", { type: "submit", class: "btn primary" }, "저장");
  const dialog = openDialog({
    title: item ? "보고서 편집" : "새 보고서",
    body: [field("이름", title), field("주기", every), dayField, field("시각", at),
      h("fieldset", null, h("legend", null, "카드"), which, picked),
      h("fieldset", null, h("legend", null, "형식"), formats),
      h("p", { class: "help" }, ONLY_WHILE_ON),
      h("p", { class: "help" }, "자동 동기화를 쓴다면 보고서 시각보다 앞에 두세요. 보고서는 자료를 새로 가져오지 않습니다.")],
    footer: [btn("취소", () => list()), ok],
    onSubmit: () => busy(ok, async () => {
      const values = (labels) => labels.map(input).filter((i) => i.checked).map((i) => i.value);
      const data = { title: title.value, every: every.value, weekday: Number(weekday.value), at: at.value.slice(0, 5),
        cards: input(which[0]).checked ? "all" : values(boxes), formats: values(formats) };
      try {
        await app.api(url(item ? `/${item.id}` : ""), item ? "PATCH" : "POST", data);
        list();
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
}
