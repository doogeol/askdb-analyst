// 설정: the AI connection and its test, snippets for other AI tools, screen and project.
import { h, icon, fill, btn, busy, callout, codeBlock, copyText, errorCallout, skeleton, toast, viewhead, when } from "./ui.js";

const MODEL_ID = /^[A-Za-z0-9._:/@-]{1,200}$/;
const CUSTOM = "(custom)";  // not a valid model ID, so it cannot collide with one
const STEPS = [["P1", "실행 파일"], ["P2", "조회 도구 연결"], ["P3", "모델 응답·도구 호출"], ["P4", "제한 확인"]];
const STATE_WORDS = { wait: "대기", run: "진행 중", ok: "통과", fail: "실패", skip: "건너뜀" };
const CARDS = {
  opencode: "이 컴퓨터의 OpenCode와 그 연결(사내 LLM 등)을 그대로 사용합니다.",
  claude_api: "ANTHROPIC_API_KEY 또는 ant auth login 을 설정한 터미널에서 실행한 경우.",
};

let app, root, ai, tools, screen, limits, projectCard;
let head = null, headFor = "";
let data = null, loadError = null, saveError = null, test = null, draft = null, diagnosis = "";

export function init(given) {
  app = given;
  ai = h("div", { class: "card" });
  tools = h("div", { class: "card" });
  screen = h("div", { class: "card" });
  projectCard = h("div", { class: "card" });
  root = document.getElementById("v-settings");
  root.append(h("div", { class: "scroll", tabindex: "-1" },
    h("div", { class: "column narrow settings" }, ai, tools, screen, projectCard)));
  buildScreen();
}

// The connection belongs to the computer, not to a project: only the unsaved choice is dropped.
// AI settings belong to this machine, not to a project: an unsaved choice survives a switch.
export function reset() {}

export const testing = () => !!test?.running;

export async function enter() {
  try {
    const [settings, last] = await Promise.all([app.api("/api/settings"), app.api("/api/settings/test")]);
    data = settings;
    test = last;
    loadError = null;
  } catch (error) {
    loadError = error;
  }
  if (app.state.view === "settings") {
    paintLimits();
    paintAi();
  }
  app.schedule();
}

// The header differs by mode and names the project in app mode: it is rebuilt when either changes.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const next = viewhead({ title: "설정" });
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

export function paint() {
  paintHead();
  paintLimits();
  paintAi();
  paintTools();
  paintProject();
  syncChoices();
}

// --- what is saved and what is chosen on screen -------------------------------------------------

const savedBackend = () => data.settings.backend || data.choice.backend || "opencode";  // with nothing found, that card shows
const savedModel = (id) => data.settings[id]?.model || "";

function ensureDraft() {
  if (draft || !data) return;
  draft = { backend: savedBackend(), models: {}, custom: {} };
  for (const backend of data.backends) {
    draft.models[backend.id] = savedModel(backend.id);
    draft.custom[backend.id] = false;
  }
}

const dirty = () => draft.backend !== savedBackend() || draft.models[draft.backend].trim() !== savedModel(draft.backend);
const modelError = () => {
  const model = draft.models[draft.backend].trim();
  return model && !MODEL_ID.test(model) ? "모델 ID는 영문·숫자와 . _ : / @ - 로 200자까지입니다." : "";
};

function chipFor(backend) {
  const chip = (tone, word) => h("span", { class: `chip ${tone}`.trim() },
    tone === "good" && icon("tick"), tone === "crit" && icon("warn"), word);
  if (backend.id === "claude_api") return backend.found ? chip("good", "사용 가능") : chip("", "인증 없음");
  if (!backend.found) return chip("", "설치 안 됨");
  if (!backend.supported) return chip("crit", backend.version ? `지원 안 함 (${backend.version.split(".")[0]}.x)` : "버전 확인 실패");
  const proof = proofOf(backend);
  if (proof?.ok) return chip("good", `사용 가능 · ${backend.version}`);
  if (proof) return chip("crit", proof.failed.includes("P4") ? "제한 확인 실패" : "연결 테스트 실패");
  return chip("warn", "연결 테스트 필요");
}

// A test result holds for the model it ran with, so an unsaved model has none.
const proofOf = (backend) => (draft.models[backend.id].trim() === savedModel(backend.id) ? backend.proof : null);

// --- AI connection ------------------------------------------------------------------------------

let slots = null;

function paintAi() {
  if (!data) {
    slots = null;
    fill(ai, h("h2", null, "AI 연결"), loadError
      ? [errorCallout(loadError, "설정을 불러오지 못했습니다."), h("div", { class: "row" }, btn("다시 시도", enter))]
      : [h("p", { class: "help" }, "이 컴퓨터에서 쓸 수 있는 연결을 찾는 중입니다."), skeleton()]);
    return;
  }
  ensureDraft();
  if (!slots) {
    slots = { error: h("div"), choices: h("fieldset", { class: "options-list" }), detail: h("div", { class: "stack" }),
      test: h("div"), footer: h("div", { class: "block" }) };
    fill(ai, h("h2", null, "AI 연결"), slots.error, slots.choices, slots.detail, slots.test, slots.footer);
  }
  fill(slots.error, data.file_error && callout("warn", h("p", null, data.file_error)));
  paintChoices();
  // Not while someone is typing a model ID here.
  if (!(slots.detail.contains(document.activeElement) && document.activeElement.type === "text")) paintDetail();
  paintTest();
  paintFooter();
}

function paintChoices() {
  fill(slots.choices, h("legend", { class: "sr" }, "연결 방식"), data.backends.filter((b) => b.id === "opencode" || b.id === savedBackend()).map((backend) =>
    h("label", { class: "option" },
      h("input", { type: "radio", name: "backend", value: backend.id, checked: backend.id === draft.backend,
        "data-key": `backend-${backend.id}`, onchange: () => { draft.backend = backend.id; saveError = null; paintAi(); } }),
      h("span", { class: "text" }, h("b", null, backend.label), h("span", { class: "line" }, CARDS[backend.id])),
      h("span", { class: "tags" },
        h("span", { class: backend.external ? "chip warn" : "chip" }, backend.external ? "외부 전송" : "OpenCode 설정에 따름"),
        chipFor(backend)))));
}

function executableRow(backend) {
  if (backend.found && backend.supported) {
    return h("div", { class: "callout good" }, icon("tick"), h("div", { class: "body" },
      h("p", null, `찾았습니다 · 버전 ${backend.version}`),
      h("p", { class: "mono", lang: "en", translate: "no" }, backend.path),
      h("p", { class: "small muted" }, backend.source === "env" ? "ASKDB_OPENCODE_BIN 으로 지정한 파일" : "PATH 에서 찾은 파일")));
  }
  return callout("warn", [
    h("p", null, backend.reason),
    !backend.found && h("p", { class: "small" }, "이 컴퓨터에 OpenCode가 설치되어 있어야 합니다. 다른 위치라면 터미널에서 ASKDB_OPENCODE_BIN 을 지정한 뒤 askdb web 을 다시 시작하세요."),
    backend.path && h("p", { class: "mono", lang: "en", translate: "no" }, backend.path),
  ]);
}

function modelField(backend) {
  const id = backend.id;
  const problem = h("p", { class: "error", id: "model-error" }, modelError());
  problem.hidden = !modelError();
  const typed = (e) => {
    draft.models[id] = e.target.value;
    problem.textContent = modelError();
    problem.hidden = !modelError();
    e.target.setAttribute("aria-invalid", String(!!modelError()));
    paintChoices();
    paintTest();
    paintFooter();
  };
  const input = (extra) => h("input", { type: "text", id: "model-id", value: draft.models[id], maxlength: "200", autocomplete: "off",
    spellcheck: "false", "aria-describedby": "model-error", "data-key": "model-id", oninput: typed, ...extra });
  if (id === "claude_api") {
    return h("div", { class: "field" }, h("label", { for: "model-id" }, "모델"), input({ placeholder: "claude-opus-5-5" }),
      h("p", { class: "help" }, "비워 두면 기본 모델을 씁니다."), problem);
  }
  const listed = backend.models;
  const saved = savedModel(id);
  const options = saved && !listed.includes(saved) ? [saved, ...listed] : listed;
  const custom = draft.custom[id] || (draft.models[id] && !options.includes(draft.models[id]));
  const select = h("select", { id: "model", "data-key": "model", onchange: (e) => {
    draft.custom[id] = e.target.value === CUSTOM;
    draft.models[id] = draft.custom[id] ? "" : e.target.value;
    paintAi();
    if (draft.custom[id]) document.getElementById("model-id")?.focus();
  } },
  h("option", { value: "" }, "기본 모델 (OpenCode 설정)"),
  options.map((m) => h("option", { value: m }, m)),
  h("option", { value: CUSTOM }, "직접 입력…"));
  select.value = custom ? CUSTOM : draft.models[id];
  return [
    h("div", { class: "field" }, h("label", { for: "model" }, "모델"), select,
      listed.length > 0 && h("p", { class: "help" }, "목록은 OpenCode가 알려 준 그대로입니다.")),
    custom && h("div", { class: "field" }, h("label", { for: "model-id" }, "모델 ID"), input({ placeholder: "provider/model" }), problem),
    backend.supported && !listed.length && callout("info", h("p", null, "모델 목록을 가져오지 못했습니다. 기본 모델을 쓰거나 모델 ID를 직접 입력하세요.")),
  ];
}

function paintDetail() {
  const backend = data.backends.find((b) => b.id === draft.backend);
  const again = h("div", { class: "row" }, btn("다시 확인", (e) => busy(e.currentTarget, async () => {
    try {
      data = await app.api("/api/settings?refresh=1");
      await app.loadStatus();
      app.paintShell();
    } catch (error) {
      saveError = error;
    }
  }).then(paintAi), { kind: "quiet small", glyph: "sync", attrs: { "data-key": "refresh" } }));
  fill(slots.detail,
    backend.id === "opencode" ? [executableRow(backend), modelField(backend)] : [
      !backend.found && callout("warn", h("p", null, backend.reason)), modelField(backend)],
    h("p", { class: "help" }, backend.destination),
    h("p", { class: "help" }, "자료 원본 파일은 보내지 않습니다. 질문, askdb가 실행한 조회의 결과, 문서에서 찾은 구절이 전송됩니다."),
    again, diagnosisBlock());
}

// Terminal-free `askdb doctor`: make it, read it, copy it, send it to whoever helps.
function diagnosisBlock() {
  const make = btn("문제 진단 결과 만들기", (e) => busy(e.currentTarget, async () => {
    try {
      diagnosis = (await app.api("/api/doctor", "POST", {})).text;
      saveError = null;
    } catch (error) {
      saveError = error;
    }
  }).then(paintAi), { kind: "quiet small", attrs: { "data-key": "diagnose" } });
  return h("div", { class: "stack" }, h("div", { class: "row" }, make),
    h("p", { class: "help" }, "연결이 안 되면 눌러 나온 내용을 복사해 보내 주세요. 비밀값과 주소는 가려지지만 보내기 전에 확인하세요."),
    diagnosis && codeBlock(diagnosis, { key: "diagnosis" }));
}

// --- connection test ----------------------------------------------------------------------------

function stepRow(step) {
  const glyph = step.state === "run" ? h("span", { class: "spin" }) : step.state === "ok" ? icon("tick")
    : step.state === "fail" ? icon("x") : h("span", null, "–");
  return h("li", { class: step.state },
    h("div", { class: "line" }, h("span", { class: "state", "aria-hidden": "true" }, glyph),
      h("span", null, `${step.code} ${step.label}`, h("span", { class: "muted small" }, ` · ${STATE_WORDS[step.state]}`))),
    step.state === "fail" && step.hint && callout("crit", h("p", null, step.hint)),
    step.state === "fail" && step.detail && h("details", null, h("summary", { "data-key": `detail-${step.code}` }, "자세히"),
      codeBlock(step.detail)));
}

let said = "";

function paintTest() {
  if (!slots) return;
  const backend = data.backends.find((b) => b.id === draft.backend);
  if (backend.id !== "opencode") { fill(slots.test); slots.test.className = ""; return; }
  slots.test.className = "block";
  const running = testing();
  const proof = proofOf(backend);
  const result = test?.result;
  const steps = test?.steps?.length ? test.steps : running ? STEPS.map(([code, label]) => ({ code, label, state: "wait" })) : [];
  const current = steps.find((s) => s.state === "run");
  said = current ? `${current.label} 확인 중` : "";
  const live = slots.test.querySelector(".live") || h("p", { class: "sr live", "aria-live": "polite" });
  const passed = !running && !dirty() && proof?.ok;
  fill(slots.test,
    h("h3", null, "연결 테스트"),
    h("p", { class: "help" }, "OpenCode가 askdb의 조회 도구만 쓰도록 제한되는지 확인합니다. 모델에 짧은 요청을 한 번 보냅니다(연습용 데이터 사용)."),
    h("div", { class: "row" },
      running ? btn("중지", (e) => busy(e.currentTarget, stopTest), { glyph: "stop", attrs: { "data-key": "test" } })
        : btn("연결 테스트", (e) => busy(e.currentTarget, startTest), { attrs: {
          "data-key": "test", disabled: !backend.supported || !!modelError(),
          title: backend.supported ? null : "OpenCode를 먼저 설치하세요." } }),
      !backend.supported && h("span", { class: "small muted" }, "OpenCode를 찾은 뒤에 테스트할 수 있습니다.")),
    live,
    steps.length > 0 && h("ol", { class: "steplist" }, steps.map(stepRow)),
    test?.error && callout("crit", h("p", { class: "message" }, test.error)),
    result?.error && callout("crit", h("p", { class: "message" }, result.error)),
    passed && callout("good", [h("p", null, "연결을 확인했습니다. 이제 질문할 수 있습니다."),
      h("p", { class: "small muted" }, `${when(proof.at)} 확인`)],
    { action: btn("질문하러 가기", () => app.go("ask"), { kind: "small", attrs: { "data-key": "to-ask" } }) }),
    !running && proof && !proof.ok && !steps.length && callout("crit",
      h("p", null, "지난 연결 테스트를 통과하지 못했습니다. 다시 실행하세요.")),
    test?.report && h("div", { class: "row" },
      btn("진단 결과 복사", (e) => copyText(test.report, null), { kind: "quiet small", glyph: "copy", attrs: { "data-key": "report" } }),
      h("span", { class: "small muted" }, "비밀값과 주소는 가려져 있습니다.")));
  if (live.textContent !== said) live.textContent = said;
}

async function startTest() {
  saveError = null;
  try {
    if (dirty() && !await save()) return;
    await app.api("/api/settings/test", "POST");
    test = { running: true, steps: [], result: null, report: null, error: null };
    paintAi();
    app.schedule();
  } catch (error) {
    saveError = error;
    paintFooter();
  }
}

async function stopTest() {
  try {
    await app.api("/api/settings/test/cancel", "POST");
    await poll();
  } catch (error) {
    app.fail(error);
  }
}

// Called by the app's polling while a test runs.
export async function poll() {
  test = await app.api("/api/settings/test");
  if (!test.running) {
    data = await app.api("/api/settings");
    await app.loadStatus();
    app.paintShell();
    if (app.state.view === "settings") paintAi();
  } else if (app.state.view === "settings" && data) {
    ensureDraft();
    paintTest();
    paintFooter();
  }
}

// --- saving -------------------------------------------------------------------------------------

function paintFooter() {
  if (!slots) return;
  const changed = dirty();
  const thenTest = changed && draft.backend === "opencode" && data.backends.find((b) => b.id === "opencode").supported;
  fill(slots.footer,
    saveError && callout("crit", h("p", { class: "message" }, saveError.message)),
    h("p", { class: "help" }, "평가 결과는 연결 방식과 모델마다 다릅니다. 바꾼 뒤에는 askdb eval 을 다시 실행하세요."),
    h("div", { class: "row end footer-actions" },
      !changed && h("span", { class: "small muted" }, "바꾼 내용이 없습니다."),
      btn(thenTest ? "저장하고 테스트" : "저장", (e) => busy(e.currentTarget, async () => {
        saveError = null;
        try {
          if (await save() && thenTest) await startTest();
        } catch (error) {
          saveError = error;
        }
      }).then(paintAi), { kind: changed ? "primary" : "", attrs: {
        "data-key": "save", disabled: !changed || testing() || !!modelError() } })));
}

async function save() {
  const model = draft.models[draft.backend].trim() || null;
  try {
    data = await app.api("/api/settings", "PUT", { backend: draft.backend, [draft.backend]: { model } });
  } catch (error) {
    saveError = error;
    paintFooter();
    return false;
  }
  draft = null;
  test = test && { ...test, steps: [], result: null, report: null, error: null };
  ensureDraft();
  toast("AI 연결을 바꿨습니다");
  await app.loadStatus();
  app.paintShell();
  paintAi();
  return true;
}

// --- tools, screen, project ---------------------------------------------------------------------

const segment = (name, label, options, checked, onchange) => h("fieldset", { class: "stack" }, h("legend", null, label),
  h("div", { class: "seg" }, options.map(([value, word]) => h("label", null,
    h("input", { type: "radio", name, value, checked: value === checked, "data-key": `${name}-${value}`,
      "data-choice": name === "mode-setting" ? "mode" : name === "theme" ? "theme" : null, onchange: () => onchange(value) }),
    h("span", null, word)))));

function paintTools() {
  const mcp = app.state.project?.mcp;
  fill(tools, h("h2", null, "OpenCode에서 직접 쓰기 (선택)"),
    h("p", { class: "help" }, "이 화면의 질문 기능에는 필요 없습니다. OpenCode 안에서 이 프로젝트의 데이터에 직접 물어보고 싶을 때만 아래 명령을 터미널에 붙여 넣으세요."),
    mcp ? [h("div", { class: "stack" }, h("h3", null, "1. 연결"), codeBlock(mcp.opencode, { key: "mcp-connect" })),
      h("div", { class: "stack" }, h("h3", null, "2. 확인"), codeBlock("opencode mcp list", { key: "mcp-check" }),
        h("p", { class: "help" }, "목록에 askdb가 보이면 됩니다."))] : skeleton());
}

function buildScreen() {
  limits = h("p", { class: "help num" });
  limits.hidden = true;
  fill(screen, h("h2", null, "화면"),
    h("div", { class: "stack" }, segment("mode-setting", "화면 모드", [["auto", "자동"], ["app", "앱"], ["desktop", "데스크톱"]], "auto",
      (value) => app.chooseMode(value)), h("p", { class: "help" }, "자동은 창 너비에 맞춥니다.")),
    segment("theme", "테마", [["auto", "자동"], ["light", "밝게"], ["dark", "어둡게"]], "auto", (value) => app.chooseTheme(value)), limits);
}

// The server's setting, shown for reference only; nothing until the conversations are loaded.
function paintLimits() {
  const limit = app.state.chats?.max_asks;
  limits.textContent = limit ? `동시 답변 ${limit}개 (ASKDB_MAX_ASKS)` : "";
  limits.hidden = !limit;
}

function syncChoices() {
  const { mode, theme } = app.choices();
  for (const radio of screen.querySelectorAll("input")) radio.checked = radio.value === (radio.name === "theme" ? theme : mode);
}

function paintProject() {
  const project = app.state.project;
  if (!project) { fill(projectCard, h("h2", null, "프로젝트"), skeleton()); return; }
  const rows = [["프로젝트 폴더", project.root], ["기준 파일", project.overrides_path]].flatMap(([label, value], i) => {
    const cell = h("dd", { class: "mono", lang: "en", translate: "no" }, value);
    return [h("dt", null, label), cell, h("dd", { class: "act" },
      btn("복사", () => copyText(value, cell), { kind: "small", glyph: "copy", attrs: { "aria-label": `${label} 복사`, "data-key": `path-${i}` } }))];
  });
  fill(projectCard, h("h2", null, `프로젝트 · ${project.id}`), h("dl", { class: "pairs" }, rows),
    app.state.mode === "app" && h("div", { class: "row" },
      btn("새 프로젝트", app.newProject, { glyph: "plus", attrs: { "data-key": "new-project" } })));
}
