// 설정 > 위키: how long one note may be (wiki_limits). No cap by default; a person may set one in characters.
// One safety ceiling stays whatever is chosen: the server refuses a note over it, with a message that says so.
import { h, fill, btn, errorCallout, skeleton, toast, num } from "./ui.js";

export const MIN_LIMIT = 1000;   // characters (wiki_limits.MIN_LIMIT)
const SETTINGS = "/api/settings/wiki";

const megabytes = (size) => `${num(Math.round(size / 1_000_000))} MB`;

export function wikiCard(app, card) {
  let now = null, failed = null, choice = "none", typed = "", saving = false;

  async function load() {
    try {
      now = await app.api(SETTINGS);
      failed = null;
      choice = now.limit === null ? "none" : "custom";
      typed = now.limit === null ? "" : String(now.limit);
    } catch (error) { failed = error; }
    paint();
  }

  async function save(problem, field) {
    let limit = null;
    if (choice === "custom") {
      const value = field.value.trim().replace(/[,\s]/g, "");
      const n = Number(value);
      if (!/^\d+$/.test(value) || !Number.isSafeInteger(n) || n < MIN_LIMIT || n > now.ceiling) {
        problem.textContent = `글자 수는 ${num(MIN_LIMIT)}에서 ${num(now.ceiling)} 사이의 숫자로 적으세요.`;
        field.setAttribute("aria-invalid", "true");
        field.focus();
        return;
      }
      limit = n;
    }
    saving = true;
    try {
      now = await app.api(SETTINGS, "PUT", { limit });
      choice = now.limit === null ? "none" : "custom";
      typed = now.limit === null ? "" : String(now.limit);
      toast(now.limit === null ? "노트 크기 제한을 없앴습니다." : `노트 크기 제한을 ${num(now.limit)}자로 정했습니다.`);
      app.wikiLimitChanged?.(now.limit);
    } catch (error) {
      saving = false;
      problem.textContent = error.message || String(error);
      return;
    }
    saving = false;
    paint();
  }

  function paint() {
    if (failed) { fill(card, errorCallout(failed, "위키 설정을 불러오지 못했습니다."), btn("다시 시도", load)); return; }
    if (!now) { fill(card, skeleton()); return; }
    const problem = h("p", { class: "error", id: "set-wiki-limit-error", role: "status" });
    const field = h("input", { type: "number", class: "input", id: "set-wiki-limit", min: String(MIN_LIMIT), max: String(now.ceiling),
      step: "1", inputmode: "numeric", value: typed, disabled: choice !== "custom", "aria-label": "글자 수",
      "aria-describedby": "set-wiki-limit-help set-wiki-limit-error", "data-key": "set-wiki-limit",
      oninput: () => { typed = field.value; problem.textContent = ""; field.removeAttribute("aria-invalid"); } });
    const radio = (value, word) => h("label", null,
      h("input", { type: "radio", name: "set-wiki-size", value, checked: choice === value, "data-key": `set-wiki-size-${value}`,
        onchange: () => {
          choice = value;
          field.disabled = value !== "custom";
          problem.textContent = "";
          if (value === "custom") field.focus();
        } }),
      h("span", null, word));
    const current = now.limit === null ? "지금: 제한 없음" : `지금: 노트 하나에 ${num(now.limit)}자까지`;
    fill(card,
      h("h3", { id: "set-wiki-size-label" }, "노트 크기 제한"),
      h("p", { class: "help" }, "노트 하나에 쓸 수 있는 글자 수입니다. 정하지 않으면 길이에 제한이 없습니다."),
      h("div", { class: "seg", role: "radiogroup", "aria-labelledby": "set-wiki-size-label" },
        radio("none", "제한 없음"), radio("custom", "직접 입력")),
      h("div", { class: "row" }, h("label", { for: "set-wiki-limit" }, "글자 수"), field, h("span", { class: "help" }, "자"),
        btn("저장", () => { if (!saving) save(problem, field); }, { kind: "small primary", attrs: { "data-key": "set-wiki-limit-save" } })),
      problem,
      h("p", { class: "help", id: "set-wiki-limit-help" },
        `${num(MIN_LIMIT)}자 이상으로 적습니다. 제한을 넘는 노트는 저장하지 않고 그 까닭을 알려 드리며, 글은 잘라 내지 않습니다.`),
      h("p", { class: "help" }, `안전을 위해 노트 하나는 ${megabytes(now.ceiling)}까지 저장합니다.`),
      h("p", { "data-key": "set-wiki-limit-now" }, current));
  }

  return { load };
}
