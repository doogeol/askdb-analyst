// 답 고르기 (design-dashboard-tree §3.1, §4.2): choosing a stored answer to put on a dashboard. The page names an
// answer by its conversation and its id; the server reads the SQL from the stored answer, never from here.
import { h, btn, openDialog, num } from "./ui.js";

export const pinnable = (entry) => !!(entry.sql && !entry.error && entry.result?.columns?.length);

// A large integer or precise decimal travels as text. Never coerce it to a JS number.
export function numberColumns(result) {
  if (result?.rows?.length !== 1 || result.truncated) return [];
  return result.columns.map((name, index) => ({ index, name, value: result.rows[0][index] }))
    .filter(({ index, value }) => Number.isFinite(value) ||
      (result.exact_numbers?.[index] && typeof value === "string" && /^-?\d+(?:\.\d+)?$/.test(value)));
}

export function numberPicker(views, forced = false) {
  const select = h("select", { class: "input", id: "dp-column", required: true });
  const preview = h("p", { class: "help", role: "status" });
  const node = h("div", { class: "field", hidden: true }, h("label", { for: "dp-column" }, "표시할 숫자 열"), select, preview);
  let choices = [];
  const sync = () => {
    node.hidden = select.disabled = !choices.length || (!forced && views?.querySelector("input:checked")?.value !== "number");
    const pick = choices.find((col) => String(col.index) === select.value);
    preview.textContent = pick ? "미리보기 · " + pick.name + "  " + pick.value : "카드에 표시할 숫자 열을 선택하세요.";
  };
  function set(entry) {
    choices = numberColumns(entry?.result);
    const options = choices.map(({ index, name, value }) =>
      h("option", { value: String(index) }, num(index + 1) + "열 · " + name + " · " + value));
    if (choices.length > 1) options.unshift(h("option", { value: "" }, "열을 선택하세요"));
    select.replaceChildren(...options);
    sync();
  }
  views?.addEventListener("change", sync);
  select.addEventListener("change", sync);
  return { node, set, valid: () => select.reportValidity(),
    fields: () => select.disabled || !select.value ? {} : { column_index: Number(select.value) } };
}

// The views an answer can be a card in, first the one that suits it best.
export function viewsOf(entry) {
  const views = [entry.chart && ["chart", "차트"], ["table", "표"],
    numberColumns(entry.result).length > 0 && ["number", "숫자 하나"]].filter(Boolean);
  const first = entry.chart ? "chart" : views.length > 1 && entry.result.columns.length === 1 ? "number" : "table";
  return { views, first };
}

const WORDS = { chart: "차트", table: "표", number: "숫자" };
const REQUIREMENT = { chart: "차트가 있는 답", number: "한 행에 숫자가 있는 답", table: "조회 결과가 있는 답" };

// -> Promise<{chat, entry, view, title} | null>. `want`: only this view is offered (a slot of that kind).
export function pickAnswer(app, { title = "답에서 고르기", ok = "고르기", want = null } = {}) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (value) => { if (!done) { done = true; resolve(value); } };
    const chats = (app.state.chats?.nodes || []).filter((n) => n.type === "chat");
    const needed = REQUIREMENT[want] || REQUIREMENT.table;
    const list = h("select", { class: "input", id: "dp-chat", "aria-label": "대화", disabled: !chats.length },
      h("option", { value: "" }, chats.length ? "대화를 고르세요" : "대화가 없습니다"),
      chats.map((n) => h("option", { value: n.id }, n.title || "제목 없는 대화")));
    const answers = h("div", { class: "dp-answers", role: "radiogroup", "aria-label": "답" });
    const guide = h("p", { class: "help" }, chats.length ? `대화를 선택한 뒤 ${needed}을 고르세요.` : `먼저 대화에서 질문해 ${needed}을 받아 보세요.`);
    const views = h("fieldset", { class: "dp-views", hidden: true }, h("legend", null, "보기"));
    const numbers = numberPicker(views);
    const name = h("input", { type: "text", class: "input", id: "dp-name", maxlength: "80", autocomplete: "off",
      placeholder: "비우면 차트 제목이나 질문으로 정합니다", "aria-label": "카드 이름" });
    const why = h("p", { class: "help", role: "alert" });
    const submit = h("button", { type: "submit", class: "btn primary", disabled: true }, ok);
    let chosen = null, turn = 0;

    const choose = (cid, entry) => {
      chosen = { chat: cid, entry: entry.id };
      const found = viewsOf(entry);
      const offered = want ? found.views.filter(([v]) => v === want) : found.views;
      const pick = offered.some(([v]) => v === found.first) ? found.first : offered[0]?.[0];
      views.replaceChildren(h("legend", null, "보기"), ...offered.map(([value, label]) => h("label", { class: "check" },
        h("input", { type: "radio", name: "dp-view", value, checked: value === pick }), label)));
      views.hidden = offered.length < 2;
      numbers.set(entry);
      submit.disabled = !offered.length;
      why.textContent = offered.length ? "" : `이 답은 ${WORDS[want] || "이"} 보기로 만들 수 없습니다.`;
    };

    list.addEventListener("change", async () => {
      chosen = null;
      numbers.set(null);
      why.textContent = "";
      views.hidden = true;
      submit.disabled = true;
      answers.replaceChildren();
      const cid = list.value, mine = ++turn;
      if (!cid) return;
      answers.replaceChildren(h("p", { class: "help", role: "status" }, "답을 불러오는 중…"));
      let got;
      try {
        got = await app.api(`${app.base()}/chats/${encodeURIComponent(cid)}`);
      } catch (failure) {
        if (mine === turn) answers.replaceChildren(h("p", { class: "help", role: "alert" }, failure.message));
        return;
      }
      if (mine !== turn) return;
      const usable = got.entries.filter(pinnable).filter((entry) =>
        !want || viewsOf(entry).views.some(([view]) => view === want)).reverse();
      if (!usable.length) {
        answers.replaceChildren(h("p", { class: "help", role: "status" }, `이 대화에는 ${needed}이 없습니다. 다른 대화를 선택하세요.`));
        return;
      }
      answers.replaceChildren(...usable.map((entry) => {
        const input = h("input", { type: "radio", name: "dp-answer", value: entry.id,
          checked: usable.length === 1, onchange: () => choose(cid, entry) });
        const rows = entry.result.rows.length;
        return h("label", { class: "check dp-answer" }, input,
          h("span", null, h("strong", null, String(entry.question || "질문 없음").slice(0, 120)),
            h("span", { class: "help" }, ` ${num(rows)}행${entry.chart ? " · 차트" : ""}`)));
      }));
      if (usable.length === 1) choose(cid, usable[0]);
    });

    const dialog = openDialog({
      title, wide: true, onClose: () => finish(null),
      body: [h("div", { class: "field" }, h("label", { for: "dp-chat" }, "대화"), list, guide), answers, views, numbers.node,
        h("div", { class: "field" }, h("label", { for: "dp-name" }, "카드 이름"), name),
        h("p", { class: "help" }, `카드는 자료가 바뀌면 다시 계산합니다(행 ${num(500)}개까지). AI는 부르지 않습니다.`), why],
      footer: [btn("취소", () => dialog.close()), submit],
      onSubmit: () => {
        const view = views.querySelector("input:checked")?.value;
        if (!chosen || !view) { why.textContent = "답과 보기를 고르세요."; return; }
        if (!numbers.valid()) return;
        finish({ ...chosen, view, ...numbers.fields(), title: name.value.trim() });
        dialog.close();
      },
    });
    list.focus();
  });
}
