// 정정 (design-ask-dashboard §A2): the dialog of an answer's 정정 button, and the "정정함" mark with
// the links to what was written. What the person types is what gets written; the answer is not copied.
import { h, btn, busy, openDialog, num } from "./ui.js";
import { start as startSync } from "./sources.js";

let app;
const redraws = new Set();  // one per question view: each redraws its marks when the list came in
let items = [], project = null, loading = 0;

export function init(given, { changed }) {
  app = given;
  redraws.add(changed);
}

export async function load() {
  const id = app.state.id, turn = ++loading;
  if (!id) return;
  let found = [];
  try {
    found = (await app.api(`${app.base(id)}/corrections`)).items;
  } catch {
    return;  // no marks; a lost connection has its own banner
  }
  if (turn !== loading || id !== app.state.id) return;
  items = found;
  project = id;
  for (const redraw of redraws) redraw();
}

const wikiHash = (path) => `#/${encodeURIComponent(app.state.id)}/wiki/${path.split("/").map(encodeURIComponent).join("/")}`;

// Puts the mark into the turn of a corrected answer, and keeps it as the list says.
export function mark(element, chat, entry) {
  if (app.state.id !== project) { items = []; project = app.state.id; load(); }
  const found = items.filter((i) => i.chat === chat && i.entry === entry);
  const last = found[found.length - 1];
  const links = found.length > 0 ? [
    last.page && h("a", { href: wikiHash(last.page), "data-key": `${entry}-fix-page` }, "위키 문서"),
    last.case && app.advanced() && h("a", { href: `#/${encodeURIComponent(app.state.id)}/review/evals`,
      "data-key": `${entry}-fix-case` }, "평가 문항")] : [];
  const key = found.length ? JSON.stringify([last.id, app.advanced(), found.length]) : "";
  let box = element.querySelector(":scope>.corrected");
  if ((box?.dataset.key || "") === key) return;
  box?.remove();
  if (!key) return;
  box = h("p", { class: "corrected", "data-key": key }, h("b", null, "정정함"),
    found.length > 1 && h("span", null, `${num(found.length)}번`), links.filter(Boolean));
  element.querySelector(":scope>footer.evidence").before(box);
}

const area = (id, rows, max, value = "") => {
  const field = h("textarea", { class: "input", id, rows: String(rows), maxlength: String(max) });
  field.value = value;
  return field;
};
const labelled = (field, label, help) => h("div", { class: "field" }, h("label", { for: field.id }, label), field,
  help && h("p", { class: "help" }, help));
const check = (label, key, on = true) => {
  const box = h("input", { type: "checkbox", checked: on, "data-key": key });
  return [box, h("label", { class: "check" }, box, h("span", null, label))];
};

// An evaluation case asks its question alone, without the conversation before it.
const LATER = "대화 중간의 질문이라 질문만으로는 같은 답이 나오지 않을 수 있어 꺼 두었습니다.";

// chat: the conversation id; entry: the answer as stored; turn: its place in the conversation, from 1.
export function open(chat, entry, turn) {
  const id = app.state.id, base = app.base(id);
  const advanced = app.advanced();  // off: no SQL is shown, so none is asked for
  const wrong = area("fix-wrong", 3, 2000);
  const right = area("fix-right", 4, 4000);
  const sql = advanced ? area("fix-sql", 6, 20000, entry.sql || "") : null;
  sql?.classList.add("mono");
  const [toWiki, wikiRow] = check("위키에 기록", "fix-wiki");
  const [toEval, evalRow] = check("평가 문항에 추가", "fix-eval", !(turn > 1));
  const evals = advanced && app.FEATURES.evals;
  const why = h("p", { class: "help", role: "alert" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "정정 저장");
  const dialog = openDialog({
    title: "정정",
    wide: true,
    body: h("div", { class: "fix-form" },
      labelled(wrong, "무엇이 틀렸나요? (필수)"),
      labelled(right, "올바른 기준 또는 답 (필수)"),
      sql && labelled(sql, "올바른 SQL (선택)",
        "답의 SQL을 미리 넣었습니다. 고쳐야 저장됩니다. 고치지 않은 SQL은 정답으로 기록하지 않습니다."),
      wikiRow, evals && evalRow, evals && turn > 1 && h("p", { class: "help" }, LATER), why),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      for (const field of [wrong, right]) {
        if (!field.value.trim()) { why.textContent = "틀린 점과 올바른 기준을 모두 적어 주세요."; field.focus(); return; }
      }
      const body = { chat, entry: entry.id, wrong: wrong.value, right: right.value, wiki: toWiki.checked,
        eval: !!evals && toEval.checked };
      if (sql && sql.value.trim()) body.sql = sql.value;
      let done;
      try {
        done = await app.api(`${base}/corrections`, "POST", body);
      } catch (error) {
        dialog.setError(error);
        return;
      }
      dialog.close();
      if (id !== app.state.id) return;
      await load();
      saved(done);
    }),
  });
  wrong.focus();
}

// What was written, and when the next answers can see it.
function saved({ correction, problem, applied, unchanged_sql: unchanged }) {
  const sync = !applied && correction.page && btn("지금 동기화", () => busy(sync, async () => {
    dialog.close();
    app.go("sources");
    await startSync().catch(app.fail);
  }), { kind: "primary", attrs: { "data-key": "fix-sync" } });
  const dialog = openDialog({
    title: "정정을 저장했습니다",
    body: h("div", { class: "fix-done" },
      correction.page && h("p", null, applied
        ? "지금부터 답을 만들 때 이 위키 문서를 검색합니다."
        : "다음 동기화부터 답에 반영됩니다."),
      correction.page && h("p", { class: "help" }, "검색에 걸려야 반영되므로 보장되지는 않습니다. 고쳐졌는지는 평가 문항으로 확인하세요."),
      correction.page && h("p", null, h("a", { href: wikiHash(correction.page), onclick: () => dialog.close() }, "위키 문서 열기")),
      correction.case && h("p", null, "평가 문항을 추가했습니다. 설정의 답변 평가에서 볼 수 있습니다."),
      unchanged && h("p", { class: "help" }, "SQL은 답의 것과 같아 저장하지 않았습니다."),
      problem && h("p", { class: "help" }, problem)),
    footer: [btn("닫기", () => dialog.close()), sync].filter(Boolean),
  });
}
