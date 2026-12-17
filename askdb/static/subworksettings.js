// 설정 › 에이전트: the sub-workers (병렬 일꾼) of heavy work (askdb/subwork.py). '병렬 일꾼 수' and '깊이' are for the
// 지식 정리(백과사전) job and 딥리서치; '창 하나의 보조 일꾼' caps the helpers of one chat or note window (자동·깊은 답).
import { btn, busy, fill, h, num, toast } from "./ui.js";

const URL_ = "/api/subwork/settings";

export function subworkCard(app, card) {
  let saved = null, draft = null, error = "";

  async function load() {
    try {
      saved = await app.api(URL_);
      draft = { workers: saved.workers, depth: saved.depth, window_helpers: saved.window_helpers, max_calls: saved.max_calls };
      error = "";
    } catch (e) { error = e.message; }
    paint();
  }

  async function save(button) {
    await busy(button, async () => {
      try {
        saved = await app.api(URL_, "PUT", draft);
        draft = { workers: saved.workers, depth: saved.depth, window_helpers: saved.window_helpers, max_calls: saved.max_calls };
        error = "";
        toast("에이전트 설정을 저장했습니다.");
      } catch (e) { error = e.message; }
    });
    paint();
  }

  const number = (key, label, [low, high], help) => h("div", { class: "field" },
    h("label", { for: `sw-${key}` }, label),
    h("input", { type: "number", id: `sw-${key}`, "data-key": `sw-${key}`, inputmode: "numeric", min: String(low),
      max: String(high), step: "1", value: String(draft[key]), "aria-describedby": `sw-${key}-help`,
      oninput: (e) => { draft[key] = Number.parseInt(e.target.value, 10); } }),
    h("p", { class: "help", id: `sw-${key}-help` }, `${num(low)}–${num(high)}. ${help}`));

  function paint() {
    if (!saved) {
      fill(card, error ? h("p", { class: "error", role: "alert" }, error) : h("p", { class: "help" }, "불러오는 중"));
      return;
    }
    fill(card, h("div", { class: "stack" },
      h("p", { class: "help" }, "큰 일을 여러 일꾼이 나눠 동시에 합니다. 일꾼마다 따로 읽기만 하는 실행이고, 일꾼이 다른 일꾼을 만들지는 않습니다. "
        + "모든 일꾼은 '동시에 실행할 수'와 연결마다의 한도 안에서 돌고, 대화 질문이 먼저입니다."),
      h("p", { class: "help", role: "note" }, saved.note),
      h("div", { class: "row wrap" },
        number("workers", "병렬 일꾼 수", saved.workers_range, "지식 정리(백과사전) 작업과 딥리서치가 한 번에 쓰는 일꾼 수입니다. 기본 4."),
        h("div", { class: "field" },
          h("label", { for: "sw-depth" }, "깊이"),
          h("select", { id: "sw-depth", "data-key": "sw-depth", "aria-describedby": "sw-depth-help",
            onchange: (e) => { draft.depth = e.target.value; } },
            [["normal", "보통"], ["deep", "깊게"]].map(([value, label]) => h("option", { value, selected: draft.depth === value }, label))),
          h("p", { class: "help", id: "sw-depth-help" }, "깊게는 점검하는 일꾼이 근거·모순·빠진 곳을 한 번 더 보고, 필요하면 한 번 더 조사합니다. 자료도 더 읽어 호출이 늘어납니다.")),
        number("window_helpers", "창 하나의 보조 일꾼", saved.window_range, "대화 창이나 노트 창 하나가 동시에 쓰는 보조 일꾼의 최대 수입니다(최대 3). 기본 3."),
        number("max_calls", "노트 AI 한 번의 모델 호출 한도", saved.calls_range, "긴 노트를 나눠 쓸 때 한 요청이 부를 수 있는 모델 호출 수입니다.")),
      error && h("p", { class: "error", role: "alert" }, error),
      h("div", { class: "row" }, btn("저장", (e) => save(e.currentTarget), { kind: "primary small", attrs: { "data-key": "sw-save" } }))));
  }

  load();
  return { load };
}
