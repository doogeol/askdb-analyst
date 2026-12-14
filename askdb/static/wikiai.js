// "AI에게 시키기" (design wiki ai §3-§4): the request, the wait and the proposal, in one dialog. The model only
// proposes: this file sends the request, shows what came back and hands it to the caller's `onApply`. It calls no
// page, draft or tree route and touches no editor. The proposal is data: it becomes text nodes only.
import { h, btn, callout, copyText, fill, num, openDialog, switchControl } from "./ui.js";
import { view as diffView } from "./diff.js";

const POLL = 1500;
const STAGES = { queued: "다른 답변이 끝나기를 기다리는 중", search: "자료 찾는 중", model: "AI가 쓰는 중" };
const PROMISE = "AI는 제안만 합니다. 적용을 눌러도 저장하기 전에는 문서가 바뀌지 않습니다.";
const COMPARED = "askdb가 계산한 비교입니다. 모델이 쓴 diff가 아닙니다.";
const EMPTY_NAME = "이름을 입력하세요.";
const EXAMPLES = {
  edit: "예: 이 내용을 표로 바꿔 줘 · 문장을 짧게 다듬어 줘 · 예외 조건을 목록으로 추가해 줘",
  new: "예: 환불 규칙을 정리한 문서를 만들어 줘",
};

// opts: {app, mode: "edit"|"new", path, title, scopes: [{key, label, from, to}], base() -> the text now,
//        folders: [{value, text}], folder, ask, render(text) -> node, open(path),
//        onApply(result, {title, folder}) -> Promise}
export async function openAssist(opts) {
  const { app, mode } = opts;
  const turn = app.state.turn;
  const url = (tail = "") => `${app.base()}/wiki/ai${tail}`;
  const scopes = (opts.scopes || []).map((s) => ({ ...s, chars: s.to - s.from }));
  let chosen = scopes[0]?.key || "";          // the part, when there is one: it is offered first
  let ask = opts.ask || "", folder = opts.folder ?? "", title = "";
  let evidence = mode === "new" && !!app.state.project?.warehouse.exists;
  let state = "ask";            // ask | wait | proposal
  let job = "", result = null, closed = false, applied = false, timers = [];

  const holder = h("div", { class: "wa" });
  const dialog = openDialog({ title: "AI에게 시키기", wide: true, body: [holder], footer: [h("span")],
    onSubmit: () => { if (state === "ask") start(); }, onClose: shut });
  const footer = dialog.form.querySelector("footer");
  const here = () => !closed && turn === app.state.turn;

  function stop() {
    for (const timer of timers) clearInterval(timer);
    timers = [];
  }

  // Closing forgets the proposal and stops a job that is still running: nothing was changed by either.
  function shut() {
    closed = true;
    stop();
    if (!applied && (job || result) && turn === app.state.turn) forget();
  }

  const forget = () => app.api(url("/cancel"), "POST", {}).catch(() => {});

  function show(next, body, buttons) {
    state = next;
    dialog.setError(null);
    fill(holder, body);
    fill(footer, buttons);
  }

  function settings() {
    return btn("설정 열기", () => { dialog.close(); app.go("settings"); }, { kind: "small", attrs: { "data-key": "wa-settings" } });
  }

  // --- asking ---------------------------------------------------------------------------------------

  const scopeNow = () => scopes.find((s) => s.key === chosen) || null;

  function sentence() {
    const found = evidence ? ", 요청으로 찾은 자료 조각(최대 5개)" : "";
    const scope = scopeNow();
    const what = mode === "edit" ? `요청, 문서 제목, 고칠 글${scope ? ` ${num(scope.chars)}자` : ""}${found}` : `요청${found}`;
    const where = app.state.status?.ai?.destination;
    return `보내는 것: ${what}. 비밀값이 든 줄은 보내지 않습니다. ${where ? `${where} ` : ""}${PROMISE}`;
  }

  function asking(problem = "", code = "") {
    stop();
    const ai = app.state.status?.ai;
    const close = btn("취소", () => dialog.close(), { attrs: { "data-key": "wa-cancel" } });
    if (!ai?.ready) {
      show("ask", [callout("warn", h("p", { class: "message" }, ai?.reason || "AI 연결을 확인하는 중입니다. 잠시 뒤에 다시 여세요.")),
        h("div", { class: "row" }, settings())], [close]);
      return;
    }
    const box = h("textarea", { class: "input wa-ask", id: "wa-ask", rows: "4", maxlength: "2000", "data-key": "wa-ask",
      placeholder: EXAMPLES[mode], "aria-describedby": "wa-sent" }, ask);
    const sent = h("p", { class: "help", id: "wa-sent" }, sentence());
    const go = h("button", { type: "submit", class: "btn primary", "data-key": "wa-go" }, "시키기");
    const check = () => {
      go.disabled = !box.value.trim();
      sent.textContent = sentence();
    };
    box.addEventListener("input", () => { ask = box.value; check(); });
    box.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (!go.disabled) start(); }
    });
    const range = mode === "edit" && h("fieldset", { class: "wa-scope" }, h("legend", null, "범위"),
      h("div", { class: "seg" }, scopes.map((s) => h("label", null,
        h("input", { type: "radio", name: "wa-scope", value: s.key, checked: s.key === chosen, "data-key": `wa-scope-${s.key}`,
          onchange: () => { chosen = s.key; check(); } }),
        h("span", null, `${s.label} · ${num(s.chars)}자`)))));
    const where = mode === "new" && h("div", { class: "field" }, h("label", { for: "wa-where" }, "위치"),
      h("select", { id: "wa-where", "data-key": "wa-where", onchange: (e) => { folder = e.currentTarget.value; } },
        opts.folders.map((o) => h("option", { value: o.value, selected: o.value === folder }, o.text))));
    const warehouse = !!app.state.project?.warehouse.exists;
    const toggle = switchControl({ label: "자료에서 찾아 근거로 쓰기", key: "wa-evidence", checked: evidence, disabled: !warehouse,
      onchange: (next) => { evidence = next; check(); } });
    show("ask", [h("div", { class: "field" }, h("label", { for: "wa-ask" }, "무엇을 할까요?"), box), range, where,
      toggle, !warehouse && h("p", { class: "help" }, "먼저 동기화하세요."), sent,
      code === "ai_not_ready" && h("div", { class: "row" }, settings())], [close, go]);
    if (problem) dialog.setError(new Error(problem));
    check();
    box.focus({ preventScroll: true });
  }

  async function start() {
    if (state !== "ask" || !ask.trim()) return;
    const scope = scopeNow();
    if (mode === "edit" && !scope) return;
    const given = { mode, ask, evidence,
      ...(mode === "edit" ? { path: opts.path, base: opts.base(), from: scope.from, to: scope.to } : {}) };
    result = null;
    job = "";
    waiting({ stage: evidence ? "search" : "model" });
    let reply;
    try {
      reply = await app.api(url(), "POST", given);
    } catch (error) {
      if (here() && state === "wait") asking(error.message, error.code);
      return;
    }
    if (!here()) { if (turn === app.state.turn) forget(); return; }
    if (state !== "wait") { forget(); return; }   // stopped before the server had answered
    job = reply.id;
    poll();
  }

  // --- waiting --------------------------------------------------------------------------------------

  function waiting(first) {
    stop();
    const began = Date.parse(first.started_at) || Date.now();
    const stage = h("span", null, STAGES[first.stage] || STAGES.model);
    const seconds = h("span", { class: "wa-seconds", "aria-hidden": "true" });
    const tick = () => { seconds.textContent = ` · ${num(Math.max(0, Math.round((Date.now() - began) / 1000)))}초`; };
    const model = app.state.status?.ai?.model_label;
    show("wait", [h("p", { class: "wa-wait" }, h("span", { class: "spin", "aria-hidden": "true" }),
      h("span", { role: "status" }, stage), seconds),
    h("p", { class: "help" }, `${model ? `${model} · ` : ""}느린 모델은 몇 분 걸릴 수 있습니다.`)],
    [btn("중지", halt, { glyph: "stop", attrs: { "data-key": "wa-stop" } })]);
    dialog.stage = stage;
    tick();
    timers.push(setInterval(tick, 1000));
    footer.querySelector("button")?.focus({ preventScroll: true });
  }

  async function halt() {
    stop();
    job = "";
    state = "stopping";
    await forget();
    if (here() && state === "stopping") asking("중지했습니다.");
  }

  function poll() {
    let looking = false;
    const mine = job;
    const look = async () => {
      if (looking) return;
      looking = true;
      let now = null;
      try {
        now = await app.api(url());
        if (here() && job === mine && state === "wait") dialog.setError(null);
      } catch (error) {
        if (here() && job === mine && state === "wait") dialog.setError(error);
      } finally {
        looking = false;
      }
      if (!now || !here() || job !== mine || state !== "wait") return;
      if (now.id !== mine) { if (!now.id) { job = ""; asking("서버가 다시 시작되어 결과가 없습니다. 다시 시키세요."); } return; }
      if (now.running) {
        const word = STAGES[now.stage] || STAGES.model;
        if (dialog.stage.textContent !== word) dialog.stage.textContent = word;
        return;
      }
      settle(now);
    };
    timers.push(setInterval(look, POLL));
  }

  function settle(now) {
    stop();
    if (now.result) {
      // a job found running when the dialog opened may have been asked about another text
      const made = now.result;
      if (made.mode !== mode || (mode === "edit" && (made.path !== opts.path || made.base !== opts.base()))) {
        job = "";
        forget();
        asking("앞서 시킨 것은 버렸습니다.");
        return;
      }
      result = made;
      title = made.title;
      proposal();
      return;
    }
    job = "";
    asking(now.error || "답을 받지 못했습니다.", now.code);
  }

  // --- the proposal ---------------------------------------------------------------------------------

  function preview() {
    const node = h("div", { class: "wa-preview wk-prose", tabindex: "0", role: "region", "aria-label": "AI 제안 미리보기",
      "data-key": "wa-preview" }, opts.render(result.text));
    for (const inner of node.querySelectorAll("button, a, input")) inner.setAttribute("tabindex", "-1");
    // read only: a link or a box in it leads nowhere
    node.addEventListener("click", (e) => {
      if (e.target.closest("button, a, input, label")) { e.preventDefault(); e.stopPropagation(); }
    }, true);
    return node;
  }

  function compared() {
    const patch = result.patch;
    if (!patch?.text) return [h("p", { class: "help" }, "차이가 커서 비교를 그리지 못했습니다."), preview()];
    return [h("p", { class: "help dv-prov" }, COMPARED),
      patch.note && h("p", { class: "help" }, patch.note),
      patch.truncated && h("p", { class: "help" }, "비교가 길어 앞부분만 보여 줍니다."),
      h("div", { class: "wa-diff", tabindex: "0", role: "region", "aria-label": "바뀐 곳" },
        diffView(patch.text, { mode: "unified", key: "wa-diff" }))];
  }

  function sentLine() {
    const sent = result.sent;
    const found = sent.snippets.map((s) => `${s.source}/${s.path} ${s.lines.replace("-", "–")}행`);
    const parts = [`요청 ${num(sent.ask)}자`, mode === "edit" && `고칠 글 ${num(sent.scope)}자`,
      found.length > 0 && `자료 조각 ${num(found.length)}개: ${found.join(", ")}`].filter(Boolean);
    return `보낸 것: ${parts.join(" · ")}${sent.destination ? `. ${sent.destination}` : ""}`;
  }

  function again() {
    job = "";
    result = null;
    forget();
    asking();
  }

  function proposal() {
    const drop = btn("버리기", () => dialog.close(), { attrs: { "data-key": "wa-drop" } });
    const retry = btn("다시 시키기", again, { attrs: { "data-key": "wa-again" } });
    const head = h("p", { class: "wa-head" }, h("span", null, result.summary || "요약 없음"),
      !result.unchanged && result.patch && h("span", { class: "wa-count mono" }, `+${num(result.patch.added)} −${num(result.patch.deleted)}`));
    if (result.unchanged) {
      show("proposal", [head, callout("info", h("p", { class: "message" }, "바꿀 것이 없다고 답했습니다."))],
        [btn("닫기", () => dialog.close(), { attrs: { "data-key": "wa-close" } }), retry]);
      retry.focus({ preventScroll: true });
      return;
    }
    const notices = result.notices.length > 0 && callout("warn", h("ul", { class: "wa-notices" }, result.notices.map((n) =>
      h("li", null, n.text, n.code === "exists" && [" ", btn("버리고 그 문서 열기", () => { dialog.close(); opts.open(n.path); },
        { kind: "quiet small", attrs: { "data-key": "wa-open" } })]))));
    const shown = h("div", { class: "wa-shown" });
    let tabs = null;
    if (mode === "edit") {
      const pick = (value) => fill(shown, value === "diff" ? compared() : preview());
      tabs = h("fieldset", { class: "wa-tabs" }, h("legend", { class: "sr" }, "제안 보기"),
        h("div", { class: "seg" }, [["diff", "바뀐 곳"], ["view", "미리보기"]].map(([value, word]) => h("label", null,
          h("input", { type: "radio", name: "wa-tab", value, checked: value === "diff", "data-key": `wa-tab-${value}`,
            onchange: () => pick(value) }), h("span", null, word)))));
      pick("diff");
    } else {
      fill(shown, preview());
    }
    const name = mode === "new" && h("div", { class: "field" }, h("label", { for: "wa-title" }, "제목"),
      h("input", { type: "text", id: "wa-title", maxlength: "120", autocomplete: "off", value: title, "data-key": "wa-title",
        oninput: (e) => { title = e.currentTarget.value; } }));
    const copy = btn("제안 복사", () => copyText(mode === "edit" ? result.now : result.text), { kind: "quiet",
      attrs: { "data-key": "wa-copy" } });
    const apply = btn("적용", async () => {
      if (mode === "new" && !title.trim()) { dialog.setError(new Error(EMPTY_NAME)); return; }
      apply.disabled = true;
      dialog.setError(null);
      try {
        applied = true;   // the caller closes the dialog: that is no refusal of the proposal
        await opts.onApply(result, { title, folder, close: () => { dialog.close(); forget(); } });
      } catch (error) {
        applied = false;
        if (!here()) return;
        apply.disabled = false;
        dialog.setError(error);
      }
    }, { kind: "primary", attrs: { "data-key": "wa-apply" } });
    show("proposal", [head, notices, name, tabs, shown, h("p", { class: "help" }, sentLine()),
      mode === "edit" && h("p", { class: "help" }, "적용 전 글은 '이전 버전'에 남습니다.")], [drop, retry, copy, apply]);
    // not on 적용: an Enter pressed for something else must not apply
    shown.querySelector("[tabindex]")?.focus({ preventScroll: true });
  }

  // --- opening --------------------------------------------------------------------------------------

  waiting({ stage: "model" });
  dialog.stage.textContent = "연결을 확인하는 중";
  let now = null;
  try {
    [now] = await Promise.all([app.api(url()), app.loadStatus().catch(() => {})]);
  } catch {
    // the start says what is wrong
  }
  if (!here()) return;
  if (now?.running) {
    job = now.id;
    waiting(now);
    poll();
  } else {
    asking();
  }
}
