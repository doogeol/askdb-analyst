// 설정 > 의미 검색: one card, 'AI 검색 색인(의미 검색)'. The switch and 자동 업데이트 are the person's; the index belongs to
// the open project. The status first (is it used, how far it is), then the actions, each with its sentence beside it.
import { h, fill, btn, callout, errorCallout, switchControl, skeleton, summary, toast, num, bytes, confirmDialog, busy, when } from "./ui.js";
import { nudge } from "./semanticstatus.js";

export const TITLE = "AI 검색 색인(의미 검색)";
const WHAT = "단어가 달라도 뜻이 비슷한 문서 조각을 함께 찾습니다 (예: 퇴직금 ↔ 퇴직연금). 이 PC 안에서만 계산하며 인터넷을 쓰지 않습니다.";
const MISSING = "이 설치본에는 의미 검색 모델 파일이 들어 있지 않습니다. 질문에 답할 때 키워드(단어) 검색만 씁니다.";
const OFF = "꺼져 있으면 키워드(단어) 검색만 씁니다. 만들어 둔 색인은 지우지 않습니다.";
const POLL_MS = 2000;
// The actions: [label, sentence]. The sentence stands beside the button, not in a tooltip.
export const ACTIONS = {
  update: ["업데이트", "바뀐 자료만 처리합니다. 빠르고 안전합니다."],
  rebuild: ["새로 만들기", "색인을 처음부터 다시 만듭니다. 모델을 바꿨을 때, 검색이 이상할 때, 색인이 깨졌을 때 쓰세요."],
  pause: ["일시정지", "잠시 멈췄다가 이어서 합니다."],
  resume: ["재개", "잠시 멈췄다가 이어서 합니다."],
  stop: ["중지", "이번 작업을 끝냅니다. 만든 부분은 남고, 새로 만들기였다면 지금 색인을 그대로 씁니다."],
  verify: ["점검", "색인이 문서와 맞는지 확인합니다 (빠진 조각, 남은 벡터, 벡터 길이, 모델)."],
};
const AUTO = [["sync", "동기화 직후"], ["idle", "유휴일 때만"], ["off", "끔"]];
const AUTO_HELP = "동기화가 끝나거나 위키처럼 색인되는 글이 바뀌면 바뀐 조각을 모아 뒤에서 천천히 색인합니다. 질문에 답하는 동안과 배터리 사용 중에는 쉽니다.";
const SELFTEST_HELP = "모델이 뜻이 같은 문장끼리 짝을 맞게 찾는지 몇 문장으로 확인합니다.";
const COMPARE_HELP = "단어가 달라도 뜻이 같은 문장을 찾는지 직접 확인합니다.";
// 계산 장치: where the index embeds. Questions always embed on the CPU (the server says so in query_line).
const DEVICES = [["auto", "자동"], ["cpu", "CPU만"], ["gpu", "GPU 우선"]];
const DEVICE_HELP = "자동은 그래픽 장치가 있고 결과가 CPU와 같을 때만 그래픽 장치를 씁니다. 바꾸면 다음 색인 작업부터 적용됩니다.";
const THREADS_HELP = "CPU로 계산할 때 쓰는 스레드 수입니다. 자동은 코어 수에 맞춰 화면이 느려지지 않게 하나를 남깁니다.";
const BENCH_HELP = "CPU와 그래픽 장치로 시험 조각 200개를 계산해 속도와 결과 일치도를 비교합니다 (문서 내용은 쓰지 않습니다).";
const DOCS_HINT = (docs) => `자세한 내용은 설명서 ${docs || "docs/gpu-embeddings.md"} 를 보세요.`;
const MAX_THREADS = 16;
const MEMORY_HELP = "색인을 만드는 작업이 이보다 많은 메모리를 쓰면 한 번에 처리하는 양을 줄이고, 그래픽 장치라면 CPU로 바꿉니다.";
const MEMORY_CHOICES = [1024, 2048, 4096, 8192];
const FOUND = { words: "키워드", meaning: "의미", both: "둘 다" };
const NOTE_PHASES = new Set(["behind", "running", "paused", "empty"]);
const ACTIVE = new Set(["running", "paused"]);

const rateText = (rate) => (typeof rate === "number" ? num(Math.round(rate * 10) / 10) : "–");
const parityText = (value) => (typeof value === "number" ? value.toFixed(4) : "–");
const score = (value) => (typeof value === "number" ? value.toFixed(2) : "–");
const updatedText = (now) => (now.updated_at ? `마지막 업데이트 ${when(now.updated_at)}` : "마지막 업데이트: 아직 없음");
const countsText = (c) => `조각 ${num(c.chunks || 0)} · 색인됨 ${num(c.indexed || 0)} · 오래된 ${num(c.stale || 0)} · 실패 ${num(c.failed || 0)}`;
const sizeText = (now) => `색인 크기 ${bytes(now.bytes || 0)} (이 PC에만 둡니다. 백업에는 넣지 않고, 지우면 다시 만듭니다)`;
const modelText = (m) => [m.name, m.id, m.version && `버전 ${m.version}`, m.dim && `${num(m.dim)}차원`,
  `${m.licence || "MIT"} 라이선스`, "앱에 포함, 오프라인"].filter(Boolean).join(" · ");

// The minutes a 새로 만들기 may take: from the chunks and the speed the 시험 measured, else a range.
export function estimate(chunks, msPerChunk) {
  if (!chunks || !msPerChunk) return "조각 수에 따라 몇 분에서 수십 분 걸립니다.";
  const minutes = Math.max(1, Math.round((chunks * msPerChunk) / 60000));
  return `조각 ${num(chunks)}개 · 약 ${num(minutes)}분 이상 걸립니다 (질문에 답하는 동안에는 쉬어서 더 걸릴 수 있습니다).`;
}

export function searchCard(app, card) {
  let now = null, failed = null, timer = null, licence = null, msPerChunk = null;
  let checked = null, tested = null, compared = null, benched = null, shownFor;
  const path = () => (app.state.id ? `${app.base()}/semantic` : null);

  // Made once: a poll must not fold the licence shut, empty the search box or drop a result.
  const licenceBox = h("div");
  const details = h("details", { class: "set-licence-box", ontoggle: () => { if (details.open) showLicence(); } },
    summary("모델 라이선스 (MIT) 보기", { "data-key": "set-semantic-licence" }), licenceBox);
  const verifyOut = h("div", { class: "sem-out", "aria-live": "polite" });
  const testOut = h("div", { class: "sem-out", "aria-live": "polite" });
  const compareOut = h("div", { class: "sem-out", "aria-live": "polite" });
  const query = h("input", { type: "text", autocomplete: "off", maxlength: "500", "aria-label": "검색해 볼 문장",
    placeholder: "예: 퇴직하면 받는 돈", "data-key": "set-semantic-q" });
  const compareButton = h("button", { type: "submit", class: "btn", "data-key": "set-semantic-compare" }, "검색해 보기");
  const compareForm = h("form", { class: "sem-try", onsubmit: (e) => { e.preventDefault(); busy(compareButton, runCompare); } },
    query, compareButton);
  const testButton = btn("의미 검색 시험", () => busy(testButton, runSelftest), { attrs: { "data-key": "set-semantic-selftest" } });
  const benchOut = h("div", { class: "sem-out", "aria-live": "polite" });
  const benchButton = btn("장치 시험", () => busy(benchButton, runBench), { kind: "small", attrs: { "data-key": "set-semantic-bench" } });
  const threads = h("select", { id: "set-semantic-threads", class: "input", "data-key": "set-semantic-threads",
    "aria-describedby": "set-semantic-threads-help", onchange: () => {
      const value = Number(threads.value);
      send("", "PUT", { threads: value }, `스레드 수: ${value ? num(value) : "자동"}`);
    } },
  h("option", { value: "0" }, "자동"),
  Array.from({ length: MAX_THREADS }, (_, i) => h("option", { value: String(i + 1) }, String(i + 1))));
  const memory = h("select", { id: "set-semantic-memory", class: "input", "data-key": "set-semantic-memory",
    "aria-describedby": "set-semantic-memory-help", onchange: () => {
      const value = Number(memory.value);
      send("", "PUT", { memory_mb: value }, `색인 메모리 한도: ${num(value)} MB`);
    } },
  MEMORY_CHOICES.map((mb) => h("option", { value: String(mb) }, `${num(mb)} MB`)));
  const verifyButton = btn(ACTIONS.verify[0], () => busy(verifyButton, runVerify), { kind: "small", attrs: { "data-key": "set-semantic-verify" } });

  async function load() {
    clearTimeout(timer);
    const where = path();
    if (app.state.id !== shownFor) {  // another project: the results of the last one go
      shownFor = app.state.id;
      checked = tested = compared = benched = null;
      query.value = "";
      paintVerify(); paintSelftest(); paintCompare(); paintBench();
    }
    if (!where) { now = null; failed = null; paint(); return; }
    try { now = await app.api(where); failed = null; } catch (error) { failed = error; }
    paint();
    if (ACTIVE.has(now?.phase) && app.state.view === "settings") timer = setTimeout(load, POLL_MS);
  }

  async function send(suffix, method, body, done) {
    try {
      now = await app.api(path() + suffix, method, body);
      failed = null;
      if (done) toast(done);
      if (suffix === "/update" || suffix === "/rebuild") { checked = null; paintVerify(); }  // the last 점검 no longer holds
    } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
    }
    nudge(app);
    await load();
  }

  async function rebuild() {
    const c = now?.counts || {};
    const meanwhile = c.indexed > 0
      ? "새 색인이 다 만들어질 때까지 지금 색인을 그대로 씁니다."
      : "지금은 색인이 없어서, 다 만들어질 때까지 키워드(단어)로만 찾습니다.";
    const ok = await confirmDialog({ title: "색인 새로 만들기", ok: "새로 만들기",
      text: `${estimate(c.chunks, msPerChunk)} ${meanwhile} 새로 만들기가 실패하거나 중지되면 아무것도 바뀌지 않습니다.` });
    if (ok) await send("/rebuild", "POST", {}, "새로 만들기를 시작했습니다. 끝날 때까지 지금 색인을 씁니다.");
  }

  async function runVerify() {
    try { checked = await app.api(path() + "/verify", "POST", {}); } catch (error) { checked = { error }; }
    paintVerify();
  }

  function paintVerify() {
    if (!checked) { fill(verifyOut); return; }
    if (checked.error) { fill(verifyOut, errorCallout(checked.error, "점검하지 못했습니다.")); return; }
    const problems = checked.problems || [];
    const fix = checked.fix && btn(checked.fix_words || (checked.fix === "rebuild" ? ACTIONS.rebuild[0] : "업데이트로 고치기"), () =>
      (checked.fix === "rebuild" ? rebuild() : send("/update", "POST", {}, "업데이트를 시작했습니다.")),
    { kind: "small", attrs: { "data-key": "set-semantic-fix" } });
    fill(verifyOut, callout(checked.ok ? "good" : "warn", [
      h("p", null, checked.line || (checked.ok ? "문제 없음" : "문제가 있습니다.")),
      problems.length > 0 && h("ul", { class: "sem-problems" }, problems.map((p) =>
        h("li", null, p.words))),  // the words already carry the count
    ], { action: fix || null }));
  }

  async function runSelftest() {
    try {
      tested = await app.api(path() + "/selftest", "POST", {});
      if (tested.ms_per_chunk) msPerChunk = tested.ms_per_chunk;
    } catch (error) { tested = { error }; }
    paintSelftest();
  }

  function paintSelftest() {
    if (!tested) { fill(testOut); return; }
    if (tested.error && !tested.checks?.length) {
      fill(testOut, tested.error instanceof Error ? errorCallout(tested.error, "시험하지 못했습니다.")
        : callout("warn", h("p", null, tested.line || String(tested.error))));
      return;
    }
    fill(testOut, h("p", { class: tested.ok ? "sem-pass" : "sem-fail" }, tested.line || ""),
      h("ul", { class: "sem-checks" }, (tested.checks || []).map((c) => h("li", null,
        h("span", { class: c.ok ? "sem-mark ok" : "sem-mark no", "aria-label": c.ok ? "맞음" : "틀림" }, c.ok ? "✓" : "✗"),
        h("span", null, `${c.query} → ${c.got || "찾지 못함"}`),
        h("span", { class: "sem-score" }, `점수 ${score(c.score)}`),
        !c.ok && c.expected && h("span", { class: "help" }, ` (맞는 짝: ${c.expected})`)))));
  }

  async function runCompare() {
    const q = query.value.trim();
    if (!q) { query.focus(); return; }
    try { compared = await app.api(path() + "/compare", "POST", { q }); } catch (error) { compared = { error }; }
    paintCompare();
  }

  const rowPlace = (row) => `${row.source}/${row.path}${row.start_line ? `:${row.start_line}` : ""}`;
  function column(title, rows, combined) {
    return h("div", { class: "sem-col" }, h("h4", null, title),
      rows?.length ? h("ol", { class: "sem-hits" }, rows.slice(0, 5).map((row) => h("li", null,
        h("div", { class: "sem-hit-head" },
          h("span", { class: "sem-path" }, rowPlace(row)),
          combined ? h("span", { class: `chip sem-found found-${row.found || "words"}` }, FOUND[row.found] || "키워드")
            : h("span", { class: "sem-score" }, score(row.score))),
        combined && h("span", { class: "sem-score" }, [row.scores?.words != null && `키워드 ${score(row.scores.words)}`,
          row.scores?.meaning != null && `의미 ${score(row.scores.meaning)}`].filter(Boolean).join(" · ")),
        row.excerpt && h("p", { class: "sem-excerpt" }, row.excerpt))))
        : h("p", { class: "help" }, "찾은 조각 없음"));
  }

  function paintCompare() {
    if (!compared) { fill(compareOut); return; }
    if (compared.error) { fill(compareOut, errorCallout(compared.error, "검색하지 못했습니다.")); return; }
    fill(compareOut,
      compared.why_text && callout("info", h("p", null, `의미 검색이 돌지 않았습니다: ${compared.why_text}`)),
      h("div", { class: "sem-compare" },
        column("키워드", compared.keyword, false), column("의미", compared.meaning, false), column("함께", compared.combined, true)));
  }

  async function runBench() {
    try { benched = await app.api(path() + "/benchmark", "POST", { device: "auto", chunks: 200 }); } catch (error) { benched = { error }; }
    paintBench();
  }

  function paintBench() {
    if (!benched) { fill(benchOut); return; }
    const rows = benched.rows || [];
    if (benched.error && !rows.length) {
      const error = benched.error instanceof Error ? benched.error : new Error(String(benched.error));
      fill(benchOut, errorCallout(error, "장치를 시험하지 못했습니다."));
      return;
    }
    fill(benchOut, benched.line && h("p", { class: benched.ok ? "sem-pass" : "sem-fail" }, benched.line),
      rows.length > 0 && h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "장치 시험 결과" },
        h("table", { class: "sem-bench" },
          h("thead", null, h("tr", null, ["장치", "초당 조각 수", "일치도", "최대 메모리", "결과"].map((cell) => h("th", { scope: "col" }, cell)))),
          h("tbody", null, rows.map((row) => h("tr", null,
            h("td", null, row.name || row.provider || ""),
            h("td", { class: "sem-num" }, rateText(row.rate)),
            h("td", { class: "sem-num" }, parityText(row.parity)),
            h("td", { class: "sem-num" }, typeof row.peak_mb === "number" ? `${num(Math.round(row.peak_mb))} MB` : "–"),
            h("td", { class: row.ok ? "sem-pass" : "sem-fail" }, row.result || "")))))));
  }

  async function showLicence() {
    if (licence === null) {
      try { licence = (await app.api("/api/settings/semantic/licence")).text; } catch (error) { licence = ""; }
    }
    licenceBox.replaceChildren(licence ? h("pre", { class: "set-licence" }, licence) : h("p", { class: "help" }, "라이선스 파일을 읽지 못했습니다."));
  }

  // One action as a row: the button, and what it does in one sentence beside it.
  const action = (button, sentence) => h("div", { class: "sem-act" }, button, h("p", { class: "help" }, sentence));
  const actionButton = (id, run, kind = "small") => btn(ACTIONS[id][0], run, { kind, attrs: { "data-key": `set-semantic-${id}` } });

  // The texts a poll may change in place: buttons, focus and the open parts stay where they are.
  const TEXTS = {
    use: () => now.use?.line || "",
    line: () => now.line || "",
    updated: () => updatedText(now),
    counts: () => countsText(now.counts || {}),
    size: () => sizeText(now),
    usage: () => now.usage?.line || "",
    device: () => now.device?.line || "",
    available: () => now.device?.available_line || "",
    rate: () => now.device?.rate_line || "",
    memory: () => now.device?.memory_line || "",
    parity: () => now.device?.parity_line || "",
    query: () => now.device?.query_line || "",
  };
  const text = (key, cls) => h("p", { class: cls, "data-semantic": key }, TEXTS[key]());

  // The select is made once; a poll sets its value unless the person is on it.
  function paintThreads() {
    const value = String(now?.device?.threads_setting || 0);
    if (document.activeElement !== threads && threads.value !== value) threads.value = value;
    const limit = String(now?.device?.memory_mb || 2048);
    if (document.activeElement !== memory && memory.value !== limit) memory.value = limit;
  }

  // 계산 장치: shown only by a server that reports it, with the model present and 의미 검색 on.
  function deviceSection() {
    const d = now.device;
    if (!d) return null;
    paintThreads();
    const setting = d.setting || "auto";
    return h("div", { class: "sem-acts sem-device" },
      h("h3", null, "계산 장치"),
      text("device", "sem-line"), text("available", "help"),
      d.rate_line && text("rate", "help sem-num"), d.memory_line && text("memory", "help sem-num"), d.parity_line && text("parity", "help sem-num"),
      text("query", "help"),
      d.switched_line && callout("warn", h("p", null, d.switched_line)),
      d.index?.ok === false && d.index?.line && callout("warn", h("p", null, d.index.line)),
      d.cpu_only && d.note && callout("info", [h("p", null, d.note), h("p", null, DOCS_HINT(d.docs))]),
      h("div", { class: "set-row sem-auto", role: "radiogroup", "aria-labelledby": "set-semantic-device-label" },
        h("div", { class: "set-label" }, h("span", { class: "label", id: "set-semantic-device-label" }, "계산 장치"),
          h("p", { class: "help" }, DEVICE_HELP)),
        h("div", { class: "seg" }, DEVICES.map(([value, word]) => h("label", null,
          h("input", { type: "radio", name: "set-semantic-device", value, checked: value === setting,
            "data-key": `set-semantic-device-${value}`, onchange: () => send("", "PUT", { device: value }, `계산 장치: ${word}`) }),
          h("span", null, word))))),
      h("div", { class: "set-row sem-auto" },
        h("div", { class: "set-label" }, h("label", { class: "label", for: "set-semantic-threads" }, "스레드 수"),
          h("p", { class: "help", id: "set-semantic-threads-help" }, THREADS_HELP)),
        threads),
      h("div", { class: "set-row sem-auto" },
        h("div", { class: "set-label" }, h("label", { class: "label", for: "set-semantic-memory" }, "색인 메모리 한도"),
          h("p", { class: "help", id: "set-semantic-memory-help" }, MEMORY_HELP)),
        memory),
      action(benchButton, BENCH_HELP), benchOut);
  }

  let shape = "";
  function paint() {
    const nowShape = JSON.stringify([!!failed, app.state.id, now && [now.phase, now.state, now.enabled, now.auto, now.error,
      now.model?.present, now.use?.on, now.warning?.text, now.warning?.at, !!now.updated_at,
      now.device && [now.device.setting, now.device.provider, now.device.switched, now.device.cpu_only, now.device.index?.ok,
        now.device.index?.line, now.device.note, !!now.device.rate_line, !!now.device.memory_line, !!now.device.parity_line]]]);
    if (nowShape === shape && now && !failed) {
      for (const key of Object.keys(TEXTS)) {
        const node = card.querySelector(`[data-semantic="${key}"]`);
        if (node) node.textContent = TEXTS[key]();
      }
      const bar = card.querySelector('[data-semantic="bar"]');
      if (bar) bar.value = now.percent || 0;
      paintThreads();
      return;
    }
    shape = nowShape;
    if (failed) { fill(card, errorCallout(failed, "의미 검색 상태를 불러오지 못했습니다."), btn("다시 시도", load)); return; }
    if (!app.state.id) { fill(card, h("p", { class: "help" }, "프로젝트를 열면 의미 검색 상태가 보입니다.")); return; }
    if (!now) { fill(card, skeleton()); return; }
    const model = h("p", { class: "help" }, `모델: ${modelText(now.model || {})}`);
    if (!now.model?.present) {
      fill(card, h("h3", { class: "sem-title" }, TITLE), h("p", { class: "help" }, WHAT),
        callout("warn", h("p", null, MISSING), { head: "모델 없음" }), text("use", "sem-use off"), model, details);
      return;
    }
    const on = !!now.enabled, phase = now.phase, state = now.state;
    const status = h("div", { class: "sem-status" },
      text("use", now.use?.on ? "sem-use on" : "sem-use off"),
      h("p", { class: "sem-line" }, "상태: ", h("span", { "data-semantic": "line" }, TEXTS.line())),
      phase === "running" && h("progress", { max: "100", value: String(now.percent || 0), "aria-label": "색인 진행률", "data-semantic": "bar" }),
      text("updated", "help"), text("counts", "help sem-num"), model, text("size", "help sem-num"), text("usage", "help sem-num"),
      now.warning && callout("warn", h("p", null, `${now.warning.text}${now.warning.at ? ` (${when(now.warning.at)})` : ""}`),
        { head: "의미 검색 대신 키워드로만 찾은 적이 있습니다" }),
      phase === "failed" && now.error && callout("crit", h("p", null, now.error), { head: "색인 오류" }),
      on && now.note && (NOTE_PHASES.has(phase) || !now.use?.on) && h("p", { class: "help sem-note" }, now.note));
    const onoff = switchControl({ label: "의미 검색", checked: on, key: "set-semantic",
      onchange: (next) => send("", "PUT", { enabled: next }, next ? "의미 검색을 켰습니다." : "의미 검색을 껐습니다. 키워드 검색만 씁니다.") });
    const busyNow = ACTIVE.has(state);
    const actions = on && h("div", { class: "sem-acts" },
      h("h3", null, "색인 작업"),
      !busyNow && action(actionButton("update", () => send("/update", "POST", {}, "업데이트를 시작했습니다."), "primary small"), ACTIONS.update[1]),
      !busyNow && action(actionButton("rebuild", rebuild), ACTIONS.rebuild[1]),
      state === "running" && action(actionButton("pause", () => send("/pause", "POST", {}, "일시정지했습니다.")), ACTIONS.pause[1]),
      state === "paused" && action(actionButton("resume", () => send("/resume", "POST", {}, "이어서 합니다."), "primary small"), ACTIONS.resume[1]),
      busyNow && action(actionButton("stop", () => send("/stop", "POST", {}, "이번 작업을 끝냈습니다.")), ACTIONS.stop[1]),
      action(verifyButton, ACTIONS.verify[1]), verifyOut);
    const auto = on && h("div", { class: "set-row sem-auto", role: "radiogroup", "aria-labelledby": "set-semantic-auto-label" },
      h("div", { class: "set-label" }, h("span", { class: "label", id: "set-semantic-auto-label" }, "자동 업데이트"),
        h("p", { class: "help" }, AUTO_HELP)),
      h("div", { class: "seg" }, AUTO.map(([value, word]) => h("label", null,
        h("input", { type: "radio", name: "set-semantic-auto", value, checked: value === (now.auto || "sync"),
          "data-key": `set-semantic-auto-${value}`, onchange: () => send("", "PUT", { auto: value }, `자동 업데이트: ${word}`) }),
        h("span", null, word)))));
    fill(card, h("h3", { class: "sem-title" }, TITLE), status, onoff, h("p", { class: "help" }, on ? WHAT : OFF),
      actions, auto, on && deviceSection(),
      h("div", { class: "sem-acts" }, h("h3", null, "확인해 보기"), action(testButton, SELFTEST_HELP), testOut),
      h("div", { class: "sem-acts" }, h("h3", null, "검색해 보기"), h("p", { class: "help" }, COMPARE_HELP), compareForm, compareOut),
      details);
  }

  return { load };
}
