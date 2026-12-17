// 설정 › 실시간 웹: the most any website source may use in one question (design-live-web §14.4). Each source sets
// its own numbers in its detail; these are the ceiling over all of them.
import { btn, busy, fill, h, num, toast } from "./ui.js";

const URL_ = "/api/settings/live";
const FIELDS = [["pages", "쪽수", "쪽"], ["requests", "요청 수", "번"], ["seconds", "시간", "초"], ["mb", "받는 양", "MB"]];

// Whether pages that JavaScript draws can be read: the Edge/Chrome found on this PC, or why not.
export function renderLine(render) {
  if (!render || typeof render !== "object") return null;
  return h("div", { class: "stack", "data-key": "live-render" },
    h("h3", null, "자바스크립트로 그려진 페이지"),
    render.available
      ? h("p", { class: "help" }, `읽을 수 있음 · ${render.browser || "브라우저"}. 자료마다 '브라우저로 읽기'를 켠 사이트에서, `
        + `서버가 보낸 HTML에 본문이 없으면 이 브라우저를 화면 없이 열어 읽습니다(쪽마다 ${num(render.page_seconds || 40)}초까지, 읽기만 함).`)
      : h("p", { class: "help", role: "status" }, render.message || "이 PC에서 Edge나 Chrome을 찾지 못했습니다."));
}

export function liveCard(app, card) {
  let saved = null, draft = null, error = "";

  async function load() {
    try {
      saved = await app.api(URL_);
      draft = { ...saved.ceiling };
      error = "";
    } catch (e) { error = e.message; }
    paint();
  }

  async function save(button) {
    await busy(button, async () => {
      try {
        saved = await app.api(URL_, "PUT", { ceiling: draft });
        draft = { ...saved.ceiling };
        error = "";
        toast("실시간 웹 상한을 저장했습니다.");
      } catch (e) { error = e.message; }
    });
    paint();
  }

  function paint() {
    if (!saved) {
      fill(card, error ? h("p", { class: "error", role: "alert" }, error) : h("p", { class: "help" }, "불러오는 중"));
      return;
    }
    fill(card, h("div", { class: "stack" },
      h("p", { class: "help" }, "질문 하나가 사이트 하나에서 쓸 수 있는 최대치입니다. 자료마다 정한 값(자료 › 실시간으로 읽기)이 이보다 크면 이 값을 씁니다. "
        + `비워 두면 제한 없음입니다(기본: 쪽수·요청·시간 제한 없음, 받는 양 ${num(saved.defaults.mb)}MB). 제한이 없으면 모델이 많이 읽을수록 오래 걸리고 비용이 늘 수 있습니다. 언제든 중지할 수 있습니다.`),
      h("p", { class: "help" }, `많이 읽을수록 답이 늦어집니다. AI에 보내는 웹 글은 쪽수와 상관없이 한 답에 ${num(saved.web_chars)}자까지이고, 쪽마다 찾는 내용과 맞는 구절만 보냅니다.`),
      h("div", { class: "row wrap" }, FIELDS.map(([key, label, unit]) => h("div", { class: "field" },
        h("label", { for: `live-ceil-${key}` }, `${label} (${unit})`),
        h("input", { type: "number", id: `live-ceil-${key}`, "data-key": `live-ceil-${key}`, inputmode: "numeric",
          min: String(saved.lowest[key]), max: String(saved.highest[key]), step: "1", value: draft[key] === null ? "" : String(draft[key]),
          placeholder: key === "mb" ? "" : "제한 없음",
          oninput: (e) => { draft[key] = e.target.value.trim() === "" && key !== "mb" ? null : Number.parseInt(e.target.value, 10); } }),
        h("p", { class: "help" }, `${key === "mb" ? "" : "비우면 제한 없음 · "}${num(saved.lowest[key])}–${num(saved.highest[key])}`)))),
      renderLine(saved.render),
      error && h("p", { class: "error", role: "alert" }, error),
      h("div", { class: "row" }, btn("저장", (e) => save(e.currentTarget), { kind: "primary small", attrs: { "data-key": "live-ceil-save" } }))));
  }

  load();
  return { load };
}
