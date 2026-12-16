// 답 고르기 (design-dashboard-tree §3.1, §4.2): choosing a stored answer to put on a dashboard. The page names an
// answer by its conversation and its id; the server reads the SQL from the stored answer, never from here.
import { h, btn, openDialog, num } from "./ui.js";

export const pinnable = (entry) => !!(entry.sql && !entry.error && entry.result?.columns?.length);

// The views an answer can be a card in, first the one that suits it best.
export function viewsOf(entry) {
  const { rows } = entry.result;
  const views = [entry.chart && ["chart", "차트"], ["table", "표"],
    rows.length === 1 && rows[0].some((v) => typeof v === "number") && ["number", "숫자 하나"]].filter(Boolean);
  const first = entry.chart ? "chart" : views.length > 1 && entry.result.columns.length === 1 ? "number" : "table";
  return { views, first };
}

const WORDS = { chart: "차트", table: "표", number: "숫자" };

// -> Promise<{chat, entry, view, title} | null>. `want`: only this view is offered (a slot of that kind).
export function pickAnswer(app, { title = "답에서 고르기", ok = "고르기", want = null } = {}) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (value) => { if (!done) { done = true; resolve(value); } };
    const chats = (app.state.chats?.nodes || []).filter((n) => n.type === "chat");
    const list = h("select", { class: "input", id: "dp-chat", "aria-label": "대화" },
      h("option", { value: "" }, chats.length ? "대화를 고르세요" : "대화가 없습니다"),
      chats.map((n) => h("option", { value: n.id }, n.title || "제목 없는 대화")));
    const answers = h("div", { class: "dp-answers", role: "radiogroup", "aria-label": "답" });
    const views = h("fieldset", { class: "dp-views", hidden: true }, h("legend", null, "보기"));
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
      views.replaceChildren(h("legend", null, "보기"), offered.map(([value, label]) => h("label", { class: "check" },
        h("input", { type: "radio", name: "dp-view", value, checked: value === pick }), label)));
      views.hidden = false;
      submit.disabled = !offered.length;
      why.textContent = offered.length ? "" : `이 답은 ${WORDS[want] || "이"} 보기로 만들 수 없습니다.`;
    };

    list.addEventListener("change", async () => {
      chosen = null;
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
      const usable = got.entries.filter(pinnable).reverse();
      if (!usable.length) { answers.replaceChildren(h("p", { class: "help" }, "이 대화에는 고정할 수 있는 답이 없습니다. 조회 결과가 있는 답만 고를 수 있습니다.")); return; }
      answers.replaceChildren(usable.map((entry) => {
        const input = h("input", { type: "radio", name: "dp-answer", value: entry.id, onchange: () => choose(cid, entry) });
        const rows = entry.result.rows.length;
        return h("label", { class: "check dp-answer" }, input,
          h("span", null, h("strong", null, String(entry.question || "질문 없음").slice(0, 120)),
            h("span", { class: "help" }, ` ${num(rows)}행${entry.chart ? " · 차트" : ""}`)));
      }));
    });

    const dialog = openDialog({
      title, wide: true, onClose: () => finish(null),
      body: [h("div", { class: "field" }, h("label", { for: "dp-chat" }, "대화"), list), answers, views,
        h("div", { class: "field" }, h("label", { for: "dp-name" }, "카드 이름"), name),
        h("p", { class: "help" }, `카드는 자료가 바뀌면 다시 계산합니다(행 ${num(500)}개까지). AI는 부르지 않습니다.`), why],
      footer: [btn("취소", () => dialog.close()), submit],
      onSubmit: () => {
        const view = views.querySelector("input:checked")?.value;
        if (!chosen || !view) { why.textContent = "답과 보기를 고르세요."; return; }
        finish({ ...chosen, view, title: name.value.trim() });
        dialog.close();
      },
    });
    list.focus();
  });
}
