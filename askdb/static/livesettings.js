// 설정 › 실시간 웹: the most any website source may use in one question (design-live-web §14.4). Each source sets
// its own numbers in its detail; these are the ceiling over all of them.
import { btn, busy, callout, copyOrShow, fill, h, num, toast, when, DIAGNOSIS } from "./ui.js";

const URL_ = "/api/settings/live";
const CHECK_URL = "/api/settings/live/browser-check";
const MARKS = { true: ["✓", "통과"], false: ["✗", "실패"], null: ["–", "건너뜀"] };
const FIELDS = [["pages", "쪽수", "쪽"], ["requests", "요청 수", "번"], ["seconds", "시간", "초"], ["mb", "받는 양", "MB"]];

// Whether pages that JavaScript draws can be read: the Edge/Chrome found on this PC, or why not.
export function renderLine(render, extra = null) {
  if (!render || typeof render !== "object") return null;
  return h("div", { class: "stack", "data-key": "live-render" },
    h("h3", null, "자바스크립트로 그려진 페이지"),
    render.available
      ? h("p", { class: "help" }, `브라우저 찾음 · ${render.browser || "브라우저"}. 자료마다 '브라우저로 읽기'를 켠 사이트에서, `
        + `서버가 보낸 HTML에 본문이 없으면 이 브라우저를 화면 없이 열어 읽습니다(쪽마다 ${num(render.page_seconds || 40)}초까지, 읽기만 함).`)
      : h("p", { class: "help", role: "status" }, render.message || "이 PC에서 Edge나 Chrome을 찾지 못했습니다."),
    extra);
}

// The steps of one self-test of the browser (webrender.diagnose): ✓ 통과 / ✗ 실패 / – 건너뜀, each with its detail.
export function checkSteps(result) {
  return h("ul", { class: "bcheck-steps", "data-key": "browser-check-steps" }, (result.steps || []).map((step) => {
    const [glyph, word] = MARKS[step.ok === true ? "true" : step.ok === false ? "false" : "null"];
    return h("li", { class: "bcheck-step", "data-ok": String(step.ok) },
      h("span", { class: "bcheck-mark", role: "img", "aria-label": word }, glyph),
      h("div", { class: "bcheck-text" },
        h("span", { class: "bcheck-title" }, step.title),
        step.detail && h("span", { class: "small muted bcheck-detail" }, step.detail)),
      typeof step.seconds === "number" && step.seconds > 0 && h("span", { class: "small muted num bcheck-sec" }, `${step.seconds.toFixed(1)}초`));
  }));
}

export function liveCard(app, card) {
  let saved = null, draft = null, error = "";
  let startText = "", choice = "";  // the browser fields as typed: "" is the default / automatic
  let checking = false, fresh = null, checkError = "", pending = false;

  const startOf = (render) => (render.start_set == null ? "" : String(render.start_set));

  async function load() {
    try {
      saved = await app.api(URL_);
      draft = { ...saved.ceiling };
      startText = startOf(saved.render || {});
      choice = saved.render?.choice || "";
      error = "";
    } catch (e) { error = e.message; }
    paint();
    if (pending && saved) { pending = false; check(); }
  }

  // Only what changed is sent (the PUT changes only the keys it is given).
  function changes() {
    const render = saved.render || {}, out = {};
    if (Object.keys(draft).some((key) => draft[key] !== saved.ceiling[key])) out.ceiling = draft;
    if (startText.trim() !== startOf(render)) out.start_seconds = startText.trim() === "" ? null : Number(startText);
    if (choice !== (render.choice || "")) out.browser = choice || null;
    return out;
  }

  async function put(body, done) {
    try {
      saved = await app.api(URL_, "PUT", body);
      draft = { ...saved.ceiling };
      startText = startOf(saved.render || {});
      choice = saved.render?.choice || "";
      if ("browser" in body || "start_seconds" in body) fresh = null;
      error = "";
      toast(done);
      return true;
    } catch (e) { error = e.message; return false; }
  }

  async function save(button) {
    await busy(button, async () => {
      const body = changes();
      await put(Object.keys(body).length ? body : { ceiling: draft }, "실시간 웹 설정을 저장했습니다.");
    });
    paint();
  }

  async function check() {
    if (checking) return;
    if (!saved) { pending = true; return; }  // asked before the card was loaded: runs when it is
    checking = true;
    checkError = "";
    paint();
    try {
      fresh = await app.api(CHECK_URL, "POST", {});
      saved = { ...saved, render: { ...saved.render, last_check: fresh } };
    } catch (e) { checkError = e.message; }
    checking = false;
    paint();
  }

  async function useBrowser(alternative) {
    await put({ browser: alternative.choice }, `${alternative.label}로 읽도록 저장했습니다.`);
    paint();
  }

  const clock = (iso) => (iso ? when(iso) : "");

  function resultView(result, current) {
    const render = saved.render || {};
    const better = (result.alternatives || []).filter((one) => one.ok && one.choice !== (render.choice || "") && one.choice !== current);
    return h("div", { class: "stack bcheck-result", "data-key": "browser-check-result" },
      h("p", { class: "small muted" }, `${clock(result.at)}에 진단함${result.browser ? ` · ${result.browser}` : ""}`),
      result.ok && h("p", { class: "small", role: "status" },
        result.steps?.some((s) => s.key === "start-pipe" && s.ok)
          ? "주소 파일 없이 직접 연결해 시험 페이지를 읽었습니다."
          : "브라우저 연결과 시험 페이지 읽기를 통과했습니다."),
      checkSteps(result),
      !result.ok && result.advice && callout("warn", h("p", null, result.advice), { head: "이렇게 해 보세요" }),
      h("div", { class: "row wrap" },
        result.report && btn("보고서 복사", () => copyOrShow(result.report, "보고서를 복사했습니다.", "진단 보고서"),
          { kind: "small", glyph: "copy", attrs: { "data-key": "browser-check-copy" } }),
        better.map((one) => btn(`${one.label}로 읽기`, () => useBrowser(one),
          { kind: "small", attrs: { "data-key": `browser-check-use-${one.choice}` } }))));
  }

  function checkBox(render) {
    const last = fresh || render.last_check;
    const failure = render.last_check?.last_failure;
    return h("div", { class: "stack", "data-key": "browser-check-box" },
      h("div", { class: "row wrap" },
        h("button", { type: "button", class: "btn small", "data-key": "browser-check", onclick: check, disabled: checking,
          "aria-busy": checking ? "true" : null },
        checking && h("span", { class: "spin", "aria-hidden": "true" }), checking ? "진단 중… 최대 2분" : "브라우저 진단"),
        h("span", { class: "small muted" }, "창을 띄우지 않고 이 PC의 시험 페이지를 읽습니다.")),
      h("div", { role: "status", "aria-live": "polite" }, checkError && h("p", { class: "error", role: "alert" }, checkError)),
      failure && h("details", { class: "small muted", "data-key": "browser-check-failure" },
        h("summary", null, `이전 읽기 실패 기록 · ${clock(failure.at)}`),
        h("p", null, failure.message.replace(DIAGNOSIS, "").replace(/ · $/, ""))),
      last && !last.none && (fresh
        ? resultView(last, render.choice || "")
        : h("details", { "data-key": "browser-check-last" },
          h("summary", null, `마지막 진단 · ${clock(last.at)} · ${last.ok ? "통과" : "실패"}`),
          resultView(last, render.choice || ""))));
  }

  function browserFields(render) {
    const installed = render.installed || [];
    const min = render.start_min ?? 5, max = render.start_max ?? 120;
    return h("div", { class: "row wrap bcheck-fields" },
      h("div", { class: "field" },
        h("label", { for: "live-start" }, "브라우저 시작을 기다리는 시간(초)"),
        h("input", { type: "number", id: "live-start", "data-key": "live-start", inputmode: "numeric", step: "1",
          min: String(min), max: String(max), placeholder: String(render.start_default ?? ""), value: startText,
          "aria-describedby": "live-start-help", oninput: (e) => { startText = e.target.value; } }),
        h("p", { class: "help", id: "live-start-help" },
          `비워 두면 기본값(${num(render.start_default ?? 0)}초)입니다. ${num(min)}–${num(max)}. 이 PC에서 브라우저가 늦게 뜨면 늘리세요.`)),
      (installed.length > 1 || choice) && h("div", { class: "field" },
        h("label", { for: "live-browser" }, "사용할 브라우저"),
        h("select", { id: "live-browser", class: "input", "data-key": "live-browser", onchange: (e) => { choice = e.target.value; } },
          h("option", { value: "", selected: choice === "" }, "자동(Edge 먼저)"),
          installed.map((one) => h("option", { value: one.choice, selected: choice === one.choice }, one.label)),
          choice && !installed.some((one) => one.choice === choice) && h("option", { value: choice, selected: true }, `${choice} (찾지 못함)`))));
  }

  function paint() {
    if (!saved) {
      fill(card, error ? h("p", { class: "error", role: "alert" }, error) : h("p", { class: "help" }, "불러오는 중"));
      return;
    }
    const render = saved.render || {};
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
      renderLine(saved.render, [browserFields(render), checkBox(render)]),
      error && h("p", { class: "error", role: "alert" }, error),
      h("div", { class: "row" }, btn("저장", (e) => save(e.currentTarget), { kind: "primary small", attrs: { "data-key": "live-ceil-save" } }))));
  }

  load();
  return { load, check };
}
