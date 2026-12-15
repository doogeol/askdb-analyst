// 설정 > 검색: 의미 검색 (뜻이 비슷한 문장 찾기). The switch is the person's; the vectors belong to the open project.
import { h, fill, btn, callout, errorCallout, switchControl, skeleton, summary, toast, num, bytes, confirmDialog } from "./ui.js";

const WHAT = "단어가 달라도 뜻이 비슷한 문서 조각을 함께 찾습니다 (예: 퇴직금 ↔ 퇴직연금). 이 PC 안에서만 계산하며 인터넷을 쓰지 않습니다.";
const MISSING = "이 설치본에는 의미 검색 모델이 들어 있지 않아 단어 검색만 씁니다.";
const POLL_MS = 2000;

export function searchCard(app, card) {
  let now = null, failed = null, timer = null, licence = null;
  // Made once: a poll while vectors are being made must not fold it shut.
  const box = h("div");
  const details = h("details", { class: "set-licence-box", ontoggle: () => { if (details.open) showLicence(box); } },
    summary("모델 라이선스 (MIT) 보기", { "data-key": "set-semantic-licence" }), box);
  const path = () => (app.state.id ? `${app.base()}/semantic` : null);

  async function load() {
    clearTimeout(timer);
    const where = path();
    if (!where) { now = null; failed = null; paint(); return; }
    try { now = await app.api(where); failed = null; } catch (error) { failed = error; }
    paint();
    if (now?.state === "running" && app.state.view === "settings") timer = setTimeout(load, POLL_MS);
  }

  async function send(suffix, method, body, done) {
    try {
      now = await app.api(path() + suffix, method, body);
      failed = null;
      if (done) toast(done);
    } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
    }
    await load();
  }

  async function showLicence(box) {
    if (licence === null) {
      try { licence = (await app.api("/api/settings/semantic/licence")).text; } catch (error) { licence = ""; }
    }
    box.replaceChildren(licence ? h("pre", { class: "set-licence" }, licence) : h("p", { class: "help" }, "라이선스 파일을 읽지 못했습니다."));
  }

  const sizeText = () => `이 프로젝트의 의미 검색 자료: ${bytes(now.bytes)} (백업에는 넣지 않고, 지우면 다시 만듭니다)`;

  function progressLine() {
    const words = now.words;
    if (now.state === "running") {
      const percent = now.total ? Math.floor((now.done / now.total) * 100) : 0;
      return h("div", { class: "stack" },
        h("p", { "data-semantic": "count" }, `${words} ${num(now.done)}/${num(now.total)} 조각`),
        h("progress", { max: "100", value: String(percent), "aria-label": "의미 검색 준비 진행", "data-semantic": "bar" }),
        h("p", { class: "help" }, "낮은 우선순위로 만들며, 질문과 동기화는 기다리지 않습니다. 다 만들기 전에도 만든 부분은 검색에 쓰입니다."));
    }
    if (now.state === "done") return h("p", null, `${words} · ${num(now.total)} 조각`);
    if (now.state === "stopped") return h("p", null, `${words} · ${num(now.done)}/${num(now.total)} 조각. 다시 시작하면 이어서 만듭니다.`);
    if (now.state === "failed") return callout("warn", h("p", null, now.error || "만들지 못했습니다."), { head: "의미 검색 준비 오류" });
    if (now.state === "idle") return h("p", null, now.total ? `${words} · ${num(now.done)}/${num(now.total)} 조각` : `${words} · 동기화하면 만듭니다.`);
    return null;
  }

  // A poll while the same job runs changes only the numbers: buttons and focus stay where they are.
  let shape = "";
  function paint() {
    const nowShape = JSON.stringify([!!failed, app.state.id, now && [now.state, now.enabled, now.error, now.model.present]]);
    if (nowShape === shape && now?.state === "running") {
      const count = card.querySelector('[data-semantic="count"]'), bar = card.querySelector('[data-semantic="bar"]');
      const size = card.querySelector('[data-semantic="size"]');
      if (count && bar && size) {
        count.textContent = `${now.words} ${num(now.done)}/${num(now.total)} 조각`;
        bar.value = now.total ? Math.floor((now.done / now.total) * 100) : 0;
        size.textContent = sizeText();
        return;
      }
    }
    shape = nowShape;
    if (failed) { fill(card, errorCallout(failed, "의미 검색 상태를 불러오지 못했습니다."), btn("다시 시도", load)); return; }
    if (!app.state.id) { fill(card, h("p", { class: "help" }, "프로젝트를 열면 의미 검색 상태가 보입니다.")); return; }
    if (!now) { fill(card, skeleton()); return; }
    const model = h("p", { class: "help" }, `모델: ${now.model.name} · ${now.model.licence} 라이선스 · 앱에 포함, 오프라인`);
    if (!now.model.present) {
      fill(card, h("p", { class: "help" }, WHAT), callout("info", h("p", null, MISSING)));
      return;
    }
    const onoff = switchControl({ label: "의미 검색", checked: now.enabled, key: "set-semantic",
      onchange: (next) => send("", "PUT", { enabled: next }, next ? "의미 검색을 켰습니다." : "의미 검색을 껐습니다. 단어 검색만 씁니다.") });
    const actions = now.enabled && h("div", { class: "row" },
      now.state === "running" && btn("멈추기", () => send("/stop", "POST", {}, "멈췄습니다. 만든 부분은 그대로 둡니다."),
        { kind: "small", attrs: { "data-key": "set-semantic-stop" } }),
      (now.state === "stopped" || now.state === "failed" || now.state === "idle") && btn("다시 시작", () => send("/start", "POST", {}),
        { kind: "small", attrs: { "data-key": "set-semantic-start" } }),
      btn("다시 만들기", async () => {
        if (await confirmDialog({ title: "의미 검색 다시 만들기", ok: "다시 만들기",
          text: "이 프로젝트의 의미 검색 자료를 지우고 처음부터 다시 만듭니다. 그동안에는 단어 검색과 만든 부분만 씁니다." })) {
          send("/rebuild", "POST", {}, "다시 만들기 시작했습니다.");
        }
      }, { kind: "small", attrs: { "data-key": "set-semantic-rebuild" } }));
    fill(card, onoff, h("p", { class: "help" }, WHAT), model,
      now.enabled ? progressLine() : h("p", { class: "help" }, "꺼져 있으면 단어 검색만 씁니다."),
      h("p", { class: "help", "data-semantic": "size" }, sizeText()),
      actions, details);
  }

  return { load };
}
