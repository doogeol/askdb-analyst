// 그림 읽기 (docs/design-spec-images.md piece 4): the 설정 card, the per-source dialog, and a picture an answer cites.
// Pictures go to the chosen AI connection only after the person agrees, naming that connection. What a model read
// is never called 검증됨: 미검증, or 기계 대조 통과 at best.
import { h, fill, btn, bytes, callout, confirmDialog, dataTable, errorCallout, searchBox, switchControl, skeleton, toast, num, openDialog } from "./ui.js";
import { shownName } from "./upload.js";

const WHAT = "기본은 꺼짐입니다. 켜도 모델을 학습시키지 않습니다. 꺼도 그림 목록과 캡션은 저장합니다. "
  + "문서 속 그림(그림 파일, PDF·HTML·Office 문서의 그림)을 그림을 읽는 AI 모델이 한 장씩 보고 종류·설명·구조를 저장합니다. "
  + "저장한 내용은 검색과 답의 근거에 쓰이고, 답에는 그림이 작은 그림과 함께 '모델이 읽음 · 미검증'으로 표시됩니다.";
const POLL_MS = 3000;
const CLASS = { photo: "사진", screenshot: "화면", block: "블록도", flow: "순서도", timing: "타이밍도", schematic: "회로도",
  table: "표 그림", chart: "그래프", scan: "스캔 쪽", decoration: "장식" };

let shell = null;  // the app (settings.js binds it at start): its api() carries the same guards as every request
export const bind = (given) => { shell = given; };
const projectId = () => /^#\/([^/]+)/.exec(location.hash)?.[1] || "";
const base = (id = projectId()) => `/api/projects/${id}/images`;
const range = ([a, b]) => (a === b ? num(a) : `${num(a)}~${num(b)}`);

function estimateLines(est) {
  return h("ul", { class: "help img-est" },
    h("li", null, `대상 그림 ${num(est.pictures)}장 (장식·중복·이미 읽은 그림 제외)`),
    h("li", null, `예상 사용량: 입력 ${range(est.tokens_in)} 토큰, 출력 ${range(est.tokens_out)} 토큰 (추정)`),
    h("li", null, `예상 시간: ${range(est.minutes)}분. 비용은 연결 요금제와 실제 사용량에 따라 달라집니다.`));
}

// The one consent: what is sent where, with the numbers. Resolves true when the person agrees.
export function consentDialog(status, { scope, estimate }) {
  return new Promise((resolve) => {
    let answer = false;
    const s = status.support;
    const dialog = openDialog({ title: "그림 읽기 동의", wide: true,
      body: h("div", { class: "stack" },
        h("p", null, h("strong", null, scope)),
        h("p", null, status.text),
        h("dl", { class: "img-where" }, h("dt", null, "보내는 곳"), h("dd", { "data-key": "img-connection" }, s.connection || "(없음)"),
          s.destination && h("dt", null, "연결 설명"), s.destination && h("dd", null, s.destination)),
        estimateLines(estimate),
        h("p", { class: "help" }, `문서당 최대 ${num(status.limits.per_doc)}장 · 한 번에 최대 ${num(status.limits.per_run)}장. 언제든 멈출 수 있고, 읽은 것은 남습니다.`)),
      footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true, "data-key": "img-consent-cancel" } }),
        h("button", { type: "submit", class: "btn primary", "data-key": "img-agree" }, "동의하고 켜기")],
      onSubmit: () => { answer = true; dialog.close(); }, onClose: () => resolve(answer) });
  });
}

async function turnOn(app, status, body, scope, estimate) {
  if (!(await consentDialog(status, { scope, estimate }))) return null;
  return app.api(`${base()}/reading`, "PUT", { ...body, on: true, agree: true, connection: status.support.connection });
}

// --- 설정 › 그림 읽기 --------------------------------------------------------------------------------

// The status block's look per phase (view.phase from GET /reading): every state says why, not only a count.
const PHASE_KIND = { idle: "info", consent: "warn", connection: "warn", running: "info", paused: "info", failed: "crit", done: "good" };

// 남은 시간 in words: '약 4분', or '1분 미만'.
const minutesWord = (seconds) => (seconds < 60 ? "1분 미만" : `약 ${num(Math.round(seconds / 60))}분`);

// What became of a finished picture (job.recent[].outcome).
const OUTCOME = { read: "읽음", reused: "재사용", answer: "답을 쓸 수 없음", unsendable: "보낼 수 없음", skip: "건너뜀",
  failure: "실패", missing: "파일 없음" };
const PHOTO_HINT = "켜면 사진을 짧게 설명합니다(끄면 건너뜀)";
const PREFETCH_HINT = "그림이 50장보다 많으면 기본은 꺼짐: 질문의 답에 나온 그림만 필요할 때 읽습니다";

// The last finished pictures, newest first: a small picture, its kind or outcome, and the description (cut in CSS).
function recentStrip(id, recent) {
  if (!Array.isArray(recent) || !recent.length) return null;
  return h("div", { class: "img-recent-box" },
    h("p", { class: "help" }, "최근 끝난 그림"),
    h("ul", { class: "img-recent", "data-img": "recent", "aria-label": "최근 끝난 그림" },
      recent.map((r) => {
        const word = [OUTCOME[r.outcome] || r.outcome, CLASS[r.class] || r.class].filter(Boolean).join(" · ");
        return h("li", { class: "img-recent-item", "data-outcome": r.outcome || null },
          h("img", { class: "img-recent-pic", loading: "lazy", alt: `${word} · ${r.path || ""}`,
            src: `${base(id)}/${r.sha}/file?source=${encodeURIComponent(r.source || "")}` }),
          h("span", { class: "img-recent-word" }, word),
          r.description && h("span", { class: "img-recent-desc", title: r.description }, r.description));
      })));
}

// 설정 › AI 연결: the section of the same page (settings.js gives it the id set-ai).
function goConnection() {
  const section = document.getElementById("set-ai");
  if (!section) { toast("설정 › AI 연결에서 그림을 읽는 모델을 고르세요."); return; }
  const smooth = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  section.scrollIntoView({ block: "start", behavior: smooth ? "smooth" : "auto" });
  document.getElementById("set-ai-h")?.focus({ preventScroll: true });
}

async function exclusionHistory(app) {
  const project = app.state.id;
  const url = `/api/projects/${encodeURIComponent(project)}/asset-exclusions`;
  const box = h("div", { class: "stack" }, skeleton());
  const dialog = openDialog({ title: "그림 · 표 제외 기록", body: box,
    footer: btn("닫기", () => dialog.close(), { attrs: { "data-key": "img-excluded-close" } }) });
  const what = (item) => `${item.kind === "image" ? "그림" : "표"} ${item.id}`;
  const info = (item) => [what(item), item.scope === "source" ? "자료 전체" : "이 출력", item.hidden ? "제외" : "복원",
    item.at, item.actor].join(" · ");
  async function restore(item) {
    const yes = await confirmDialog({ title: `${what(item)} 복원`, ok: "복원",
      text: "저장된 답변에 다시 표시합니다. 자료 검색에는 다음 전체 동기화 후 반영됩니다." });
    if (app.state.id !== project) return;
    if (yes) {
      try {
        await app.api(url, "POST", { token: item.token, confirm: true });
        await app.refreshRelated(null, "source", project);
        if (app.state.id === project) toast("제외를 취소했습니다. 전체 동기화하면 자료 검색에도 반영됩니다.");
      } catch (error) { toast(error.message || String(error)); }
    }
    // The confirmation replaced the history dialog. Do not update its detached content.
    if (app.state.id === project && !document.querySelector("#dlg[open]")) {
      await exclusionHistory(app);
    }
  }
  async function draw() {
    try {
      const data = await app.api(url);
      fill(box, h("p", null, `자료에서 제외한 항목 ${num(data.items.length)}개`),
        data.items.map((item) => h("div", { class: "row" }, h("span", { class: "help" }, info(item)),
          btn("복원", () => restore(item), { kind: "small", attrs: { "data-key": `img-restore-${item.id}`, "aria-label": `${what(item)} 복원` } }))),
        h("details", null, h("summary", null, "최근 변경 100건까지 보기"),
          h("ul", null, data.history.map((event) => h("li", null, info(event))))));
    } catch (error) { fill(box, errorCallout(error, "제외 기록을 읽지 못했습니다.")); }
  }
  await draw();
}

export function pictureCard(app, card) {
  let now = null, failed = null, timer = null;

  async function load() {
    clearTimeout(timer);
    if (!app.state.id) { now = null; paint(); return; }
    try { now = await app.api(`${base(app.state.id)}/reading`); failed = null; } catch (error) { failed = error; }
    paint();
    const busy = now?.job?.state === "running" || now?.trial?.state === "running";
    // While something runs the card keeps asking, even after a failed request: it never goes quiet mid-run.
    if ((busy || (failed && timer !== null)) && app.state.view === "settings") timer = setTimeout(load, POLL_MS);
    else timer = null;
  }

  async function send(path, method, body, done) {
    try {
      const got = await app.api(`${base(app.state.id)}${path}`, method, body);
      if (got?.support) now = got;
      if (done) toast(done);
    } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
    }
    await load();
  }

  async function agree() {
    const got = await turnOn(app, now, { all: true }, "그림 읽기를 끈 자료를 제외하고 이 프로젝트의 모든 문서에서 그림을 읽습니다.", now.estimate_all)
      .catch((e) => { toast(e.message, { ms: 8000 }); return null; });
    if (!got) return false;
    await send("/reading/start", "POST", {}, "그림 읽기를 시작했습니다. ‘작업’에서 진행을 볼 수 있습니다.");
    return true;
  }

  function actionOf(action) {
    const small = (label, key, run) => btn(label, run, { kind: "small", attrs: { "data-key": key } });
    if (action === "pause") return small("멈추기", "img-pause", () => send("/reading/pause", "POST", {}, "멈췄습니다. 읽은 것은 남습니다."));
    if (action === "start") return small("지금 읽기", "img-start", () => send("/reading/start", "POST", {}, "그림 읽기를 시작했습니다."));
    if (action === "resume") return small("이어서 읽기", "img-start", () => send("/reading/start", "POST", {}, "그림 읽기를 이어서 시작했습니다."));
    if (action === "retry") return small("다시 시도", "img-retry", () => send("/reading/start", "POST", {}, "그림 읽기를 다시 시작했습니다."));
    if (action === "agree") return small("동의하고 켜기…", "img-agree-open", agree);
    if (action === "settings") return h("p", { class: "help", "data-img": "settings" }, "설정 › AI 연결에서 그림을 읽는 모델을 고르세요.");
    return null;
  }

  function statusBlock(view, job) {
    const phase = view?.phase || "idle";
    const running = phase === "running";
    const pace = running ? [job.rate > 0 && `분당 ${num(job.rate)}장`,
      job.eta_seconds != null && `남은 시간 ${minutesWord(job.eta_seconds)}`,
      job.per_picture != null && `한 장 평균 ${num(job.per_picture)}초`].filter(Boolean) : [];
    return h("div", { "data-img-phase": phase, role: "status", "aria-live": "polite" },
      callout(PHASE_KIND[phase] || "info", [
        h("p", null, h("strong", { "data-img": "title" }, view?.title || "")),
        h("p", { "data-img": "reason" }, view?.reason || ""),
        running && h("progress", { class: "img-progress", max: job.total ? String(job.total) : null,
          value: job.total ? String(job.done || 0) : null, "aria-label": `그림 읽기 진행 ${num(job.done || 0)}/${num(job.total || 0)}` }),
        pace.length > 0 && h("p", { class: "help", "data-img": "speed" }, pace.join(" · ")),
        running && job.waiting_seconds > 0 && h("p", { class: "help img-wait", "data-img": "waiting" },
          `요청 한도: ${num(job.waiting_seconds)}초 기다리는 중`),
        (view?.lines || []).map((line) => h("p", { class: "help" }, line)),
      ], { role: null }),
      h("div", { class: "row" }, actionOf(view?.action)));
  }

  const put = (body) => send("/reading", "PUT", body);

  function focusKinds() {
    const section = card.querySelector('[data-img="kinds"]');
    if (!section) return;
    section.scrollIntoView({ block: "center" });
    section.querySelector("input")?.focus({ preventScroll: true });
  }

  // 느림 감지 (view.slow, only while running): the words and one button per way out.
  function slowBlock(slow, speed, most) {
    if (!slow) return null;
    const run = (id) => {
      if (id === "batch") return put({ batch: true });
      if (id === "smaller") return put({ side: 768 });
      if (id === "parallel") return put({ parallel: Math.min((speed.parallel || 1) * 2, most) });
      if (id === "kinds") return focusKinds();
      if (id === "connection") return goConnection();
      return null;
    };
    return h("div", { "data-img": "slow", role: "status" },
      callout("warn", [h("p", null, slow.text || ""),
        h("div", { class: "row img-slow-actions" }, (slow.actions || []).map((a) =>
          btn(a.label, () => run(a.id), { kind: "small", attrs: { "data-key": `img-slow-${a.id}` } })))], { role: null }));
  }

  const check = (label, checked, key, onchange, hint) => h("label", { class: "img-check" },
    h("input", { type: "checkbox", checked: Boolean(checked), "data-key": key, onchange: (e) => onchange(e.target.checked) }),
    h("span", null, label, hint && h("span", { class: "help img-hint" }, hint)));

  // 무엇을 모델에게 읽힐까요: the kinds (speed.kinds) and the triage line, counted before anything starts.
  function kindsBlock(speed, view) {
    return h("fieldset", { class: "img-set", "data-img": "kinds" },
      h("legend", null, "무엇을 모델에게 읽힐까요"),
      (speed.kinds || []).map((k) => check(k.label, k.on, `img-kind-${k.id}`,
        (next) => put({ policy: { [k.id]: next } }), k.id === "photo" ? PHOTO_HINT : null)),
      view?.triage && h("p", { class: "help img-triage", "data-img": "triage" }, view.triage));
  }

  // 속도: how many at once, 묶음 읽기, 재사용, 이중 확인, 보내는 크기, 미리 모두 읽기.
  function speedBlock(speed, limits) {
    const most = limits.parallel_most || 20;
    const counts = Array.from({ length: most }, (_, i) => i + 1);
    const sides = limits.sides || [768, 1024];
    const SIDE_WORDS = { 1024: "기본 (긴 변 1024px)", 768: "작게 (긴 변 768px, 빠름)" };
    return h("fieldset", { class: "img-set", "data-img": "speed-set" },
      h("legend", null, "속도"),
      h("label", { class: "row img-field" }, "동시에 보내기",
        h("select", { "data-key": "img-parallel", onchange: (e) => put({ parallel: Number(e.target.value) }) },
          counts.map((n) => h("option", { value: String(n), selected: n === speed.parallel }, `${n}건`)))),
      check("묶음 읽기 (작은 그림 여러 장을 한 번에)", speed.batch, "img-batch", (next) => put({ batch: next })),
      check("같은 그림 재사용", speed.reuse, "img-reuse", (next) => put({ reuse: next })),
      check("이중 확인 (도표만, 느려짐)", speed.second, "img-second", (next) => send("/reading", "PUT", { second: next, on: false })),
      h("label", { class: "row img-field" }, "보내는 크기",
        h("select", { "data-key": "img-side", onchange: (e) => put({ side: Number(e.target.value) }) },
          [1024, 768].filter((n) => sides.includes(n)).map((n) =>
            h("option", { value: String(n), selected: n === speed.side }, SIDE_WORDS[n])))),
      check("미리 모두 읽기", speed.prefetch, "img-prefetch", (next) => put({ prefetch: next }), PREFETCH_HINT));
  }

  function trialBlock(trial) {
    if (!trial || trial.state === "idle") return null;
    if (trial.state === "running") return h("div", { "data-img": "trial", role: "status", "aria-live": "polite" },
      h("p", { class: "help" }, "그림 1장을 읽는 중…"));
    const sent = trial.sent;
    // What went to the model, in words only: never a pixel of the picture here.
    const parts = sent ? [sent.file, sent.type || sent.format,
      sent.bytes != null && `${num(sent.bytes)} 바이트${sent.bytes_original != null ? ` (원본 ${num(sent.bytes_original)})` : ""}`,
      sent.bytes == null && sent.bytes_original != null && `원본 ${num(sent.bytes_original)} 바이트`,
      sent.width && sent.height && `${sent.width}×${sent.height}`].filter(Boolean) : [];
    const r = trial.result;
    const took = trial.seconds != null ? ` (${num(trial.seconds)}초)` : "";
    return h("div", { class: "stack", "data-img": "trial", role: "status", "aria-live": "polite" },
      parts.length > 0 && h("p", { class: "help", "data-img": "trial-sent" }, `보낸 것: ${parts.join(" · ")}`),
      r && !trial.error && h("p", { "data-img": "trial-result" }, `결과: ${[r.label, CLASS[r.class] || r.class].filter(Boolean).join(" · ")}${took}`),
      r && !trial.error && r.description && h("p", { class: "help" }, r.description),
      trial.error && callout("crit", h("p", { "data-img": "trial-error" }, `오류: ${trial.error}${took}`), { role: null }));
  }

  function paint() {
    if (failed) { fill(card, errorCallout(failed, "그림 읽기 상태를 불러오지 못했습니다."), btn("다시 시도", load, { attrs: { "data-key": "img-retry" } })); return; }
    if (!app.state.id) { fill(card, h("p", { class: "help" }, "프로젝트를 열면 그림 읽기 상태가 보입니다.")); return; }
    if (!now) { fill(card, skeleton()); return; }
    const s = now.support, c = now.counts, job = now.job || {}, consent = now.consent, trial = now.trial || { state: "idle" };
    const running = job.state === "running";
    const status = statusBlock(now.view, job);
    const tryButton = s.ok && now.consent_current && !running && trial.state !== "running"
      && btn("그림 1장 읽어 보기", () => send("/reading/try", "POST", {}), { kind: "small quiet", attrs: { "data-key": "img-try" } });
    const tried = h("div", { class: "stack" }, tryButton, trialBlock(trial));
    const history = btn("그림 · 표 제외 기록", () => exclusionHistory(app), { kind: "quiet small", attrs: { "data-key": "img-excluded" } });
    const revoke = (consent.all || consent.sources.length || consent.docs.length)
      ? btn("모든 동의 철회", () => send("/reading", "PUT", { all: false, on: false }, "그림 읽기를 껐습니다. 읽은 것은 남습니다."),
        { attrs: { "data-key": "img-revoke" } }) : null;
    if (!s.ok) {
      fill(card, status, history, revoke, h("p", { class: "help" }, WHAT),
        h("p", { class: "help" }, `그림 ${num(c.pictures)}장은 목록과 그림 속 글자(이 PC의 글자 인식)로만 검색됩니다.`));
      return;
    }
    const stale = Boolean(consent.all || consent.sources.length || consent.docs.length) && !now.consent_current;
    const all = switchControl({ label: "모든 문서에서 그림 읽기", checked: consent.all && !stale, key: "img-all",
      onchange: async (next, element) => {
        if (next) {
          if (!(await agree())) element.setChecked(false);
        } else {
          await send("/reading", "PUT", { all: false, on: false }, "모든 문서에서 그림 읽기를 껐습니다. 읽은 것은 남습니다.");
        }
      } });
    const any = consent.all || consent.sources.length > 0 || consent.docs.length > 0;
    const cap = h("label", { class: "row img-cap" }, "문서당 최대",
      h("input", { type: "number", min: "1", max: String(now.limits.per_doc_most), value: String(now.limits.per_doc), class: "num",
        "data-key": "img-per-doc", "aria-label": "문서당 최대 그림 수",
        onchange: (e) => send("/reading", "PUT", { per_doc: Number(e.target.value), on: false }) }), "장");
    const speed = now.speed || { kinds: [], second: consent.second };
    const slow = running && slowBlock(now.view?.slow, speed, now.limits.parallel_most || 20);
    fill(card, status, slow, recentStrip(app.state.id, job.recent), tried, all,
      consent.excluded_sources?.length > 0 && h("p", { class: "help" }, `프로젝트 설정과 관계없이 그림 읽기 끔 · ${consent.excluded_sources.join(", ")}`),
      (!consent.all || stale) && revoke, h("p", { class: "help" }, WHAT),
      h("p", { class: "help", "data-key": "img-dest" }, `보내는 곳: ${s.connection}`),
      h("p", { "data-key": "img-counts" }, `그림 ${num(c.pictures)}장 · 읽음 ${num(c.read + c.agreed + c.conflict)} (기계 대조 통과 ${num(c.agreed)}, `
        + `원문과 다름 ${num(c.conflict)}) · 실패 ${num(c.failed)} · 읽지 않기 ${num(c.held)} · 남음 ${num(c.pending)}`
        + (c.over_cap ? ` · 한도 넘음 ${num(c.over_cap)}` : "")),
      c.unsynced > 0 && h("p", { class: "help" }, `읽은 그림 ${num(c.unsynced)}장은 다음 동기화 뒤 검색에 들어갑니다.`),
      !running && any && c.pending > 0 && estimateLines(now.estimate),
      kindsBlock(speed, now.view), speedBlock(speed, now.limits), cap, history,
      h("p", { class: "help" }, "자료별로 켜려면 자료 화면에서 자료 메뉴의 ‘그림 읽기…’를 고르세요. 모델이 읽은 내용은 '미검증' 또는 '기계 대조 통과'로만 표시합니다."));
  }

  return { load };
}

// --- one source -----------------------------------------------------------------------------------

export async function sourceDialog(app, sourceName) {
  let status;
  try { status = await app.api(`${base(app.state.id)}/reading?source=${encodeURIComponent(sourceName)}`); } catch (error) { toast(error.message, { ms: 8000 }); return; }
  const on = !status.consent.excluded_sources?.includes(sourceName)
    && (status.consent.all || status.consent.sources.includes(sourceName));
  const s = status.support;
  const body = h("div", { class: "stack" }, h("p", { class: "help" }, WHAT),
    !s.ok ? callout("info", [h("p", null, "그림을 읽는 모델이 연결되어 있지 않습니다."), s.reason && h("p", { class: "help" }, s.reason)])
      : h("p", null, on ? `이 자료의 그림을 읽도록 동의되어 있습니다 (보내는 곳: ${status.consent.connection}).` : "이 자료의 그림은 아직 읽지 않습니다."));
  const dialog = openDialog({ title: `그림 읽기 · ${sourceName}`, body,
    footer: [btn("닫기", () => dialog.close(), { attrs: { "data-key": "img-source-close" } }),
      (s.ok || on) && btn(on ? "이 자료 끄기" : "이 자료 켜기…", async () => {
        dialog.close();
        try {
          if (on) {
            await app.api(`${base()}/reading`, "PUT", { source: sourceName, on: false });
            toast("이 자료의 그림 읽기를 껐습니다.");
            return;
          }
          const got = await turnOn(app, status, { source: sourceName }, `자료 «${sourceName}» 의 그림을 읽습니다.`, status.estimate_source || status.estimate_all);
          if (got) {
            await app.api(`${base()}/reading/start`, "POST", {});
            toast("그림 읽기를 시작했습니다. ‘작업’에서 진행을 볼 수 있습니다.");
          }
        } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
      }, { kind: "primary", attrs: { "data-key": "img-source-toggle" } })] });
}

// --- a picture an answer cites ---------------------------------------------------------------------

const fileUrl = (item, entry) => `${base()}/${item.image}/file?source=${encodeURIComponent(item.source)}`
  + (Array.isArray(entry?.only) && entry.only.length ? `&only=${encodeURIComponent(entry.only.join(","))}` : "");

// The words under the picture: 그림 3-5 · 214쪽 · 모델이 읽음 · 미검증 (from the chunk's first line).
export function stamp(item) {
  const head = String(item.spec || "").replace(/^그림\s*/, "");
  const parts = head.split(" · ");
  const grade = /기계 대조 통과/.test(head) ? "모델이 읽음 · 기계 대조 통과" : /원문과 다름/.test(head) ? "모델이 읽음 · 원문과 다름(원문 우선)"
    : /모델이 읽은/.test(head) ? "모델이 읽음 · 미검증" : "그림 속 글자 · 글자 인식";
  return [`그림 ${parts[0] || ""}`.trim(), parts.find((p) => /쪽$/.test(p)), grade].filter(Boolean).join(" · ");
}

export function thumb(item, entry) {
  return h("button", { type: "button", class: "cite-pic", "data-key": `cite-pic-${entry.id}-${item.n}`,
    "aria-label": `${stamp(item)} 크게 보기`, onclick: () => openPicture(item, entry) },
  h("img", { src: fileUrl(item, entry), alt: stamp(item), loading: "lazy", class: "cite-pic-img" }),
  h("span", { class: "cite-pic-stamp" }, stamp(item)));
}

export async function openPicture(item, entry, title = "") {
  const box = h("div", { class: "stack" }, skeleton());
  const dialog = openDialog({ title: title || stamp(item), wide: true, body: box,
    footer: btn("닫기", () => dialog.close(), { attrs: { "data-key": "pic-close" } }) });
  let info;
  const only = Array.isArray(entry?.only) && entry.only.length ? `&only=${encodeURIComponent(entry.only.join(","))}` : "";
  try {
    info = await shell.api(`${base()}/${item.image}?source=${encodeURIComponent(item.source)}${only}`);
  } catch (error) {
    fill(box, errorCallout(error, "그림을 불러오지 못했습니다."));
    return;
  }
  const act = async (path, body, done) => {
    try {
      await shell.api(`${base()}/${item.image}/${path}`, "POST", body);
      toast(done);
    } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
  };
  const use = info.uses[0] || {};
  // 이 그림 지금 읽기: a picture with no model reading yet is read now, with the agreement that holds.
  const unread = !["read", "agreed", "conflict"].includes(info.status);
  const told = h("p", { class: "help", "data-key": "pic-now-said", role: "status", "aria-live": "polite" });
  const readNow = async () => {
    try {
      await shell.api(`${base()}/reading/now`, "POST", { shas: [info.sha || item.image] });
      told.textContent = "읽는 중입니다. 끝나면 다시 열어 보세요.";
    } catch (error) { told.textContent = error.message || String(error); }
  };
  fill(box,
    info.shown ? h("img", { class: "pic-full", src: fileUrl(item, entry), alt: stamp(item) }) : h("p", { class: "help" }, "이 형식은 화면에 보여 줄 수 없습니다."),
    h("p", { "data-key": "pic-grade" }, h("strong", null, info.grade), info.model ? ` · ${info.model}가 읽음` : "",
      info.class_word ? ` · ${info.class_word}` : ""),
    h("p", { class: "help" }, `${use.source}/${use.path}${use.page ? ` · ${use.page}쪽` : ""}${use.caption ? ` · ${use.caption}` : ""}`),
    info.description && h("p", { lang: "ko" }, info.description),
    info.facts.length > 0 && h("ul", { class: "img-facts" }, info.facts.slice(0, 40).map((f) =>
      h("li", { class: f.seen ? null : "img-unseen" }, [f.a && f.b ? `${f.a} → ${f.b}` : f.name,
        f.label ? `: ${f.label}` : "", [f.min, f.typ, f.max].some((v) => v !== null && v !== undefined)
          ? ` (${[f.min, f.typ, f.max].map((v) => (v === null || v === undefined ? "–" : v)).join(" / ")} ${f.unit || ""})` : "",
        f.seen ? "" : " · 그림 글자에서 확인 안 됨", f.agree === false ? " · 대조 불일치" : ""].join("")))),
    info.words && h("details", null, h("summary", null, "그림 속 글자 (글자 인식)"), h("pre", { class: "cite-text" }, info.words)),
    h("p", { class: "help" }, "모델이 읽은 내용은 틀릴 수 있습니다. 숫자는 원문 표·본문과 맞을 때만 믿으세요."),
    h("div", { class: "row" },
      unread && btn("이 그림 지금 읽기", readNow, { kind: "small primary", attrs: { "data-key": "pic-now" } }),
      btn("다시 읽기", () => act("again", {}, "다음 그림 읽기 때 다시 읽습니다."), { kind: "small", attrs: { "data-key": "pic-again" } }),
      btn(info.held ? "읽지 않기 해제" : "읽지 않기", () => act("hold", { on: !info.held }, info.held ? "다시 읽을 수 있습니다." : "이 그림은 보내지 않고, 읽은 내용도 다음 동기화에서 뺍니다."),
        { kind: "quiet small", attrs: { "data-key": "pic-hold" } })),
    unread && told);
}

export const CLASS_WORDS = CLASS;

// --- 그림과 표 (0.8.5): the 설정 card, the 자료 browser, a table an answer cites ----------------------------
// Listing pictures and tables happens on this PC at every sync and calls no model. Addresses are fixed route names;
// what varies (source, path, words) goes in the query string, encoded.

const project = (id = projectId()) => `/api/projects/${id}`;
const enc = encodeURIComponent;
const LISTED = "그림과 표 목록은 이 PC 안에서만 만들고 AI 모델을 부르지 않습니다. 그림을 모델이 읽는 것은 아래 ‘그림 읽기’에서 따로 동의합니다.";
const THUMBS_ONLY = "작은 그림만 고르면 그림 읽기(모델)와 원본 보기를 쓸 수 없습니다.";
const KEEPS = [["originals", "원본과 작은 그림"], ["thumbs", "작은 그림만"]];
// [key, label, unit, scale]: what is typed times scale is what is stored.
const CAPS = [["max_bytes", "그림 하나 최대 크기", "MB", 1e6], ["max_pixels", "최대 화소 수", "백만", 1e6],
  ["min_side", "아이콘으로 볼 가장 작은 변", "px", 1], ["per_doc", "문서당 최대 그림 수", "장", 1],
  ["budget_bytes", "전체 저장 한도", "GB", 1e9]];
const ORIGINS = { file: "그림 파일", pdf_bitmap: "PDF", office: "Word·Excel·한글", slide: "슬라이드", html: "HTML", mail: "메일", chat: "대화" };
const SIZES = [["small", "작음"], ["medium", "보통"], ["large", "큼"]];
const DEBOUNCE_MS = 300, PAGE = 60;
const scaled = (value, scale) => String(Math.round((value / scale) * 1000) / 1000);
const absolute = (path) => /^([A-Za-z]:)?[\\/]/.test(String(path || ""));

export function catalogCard(app, card) {
  let now = null, failed = null;

  async function load() {
    if (!app.state.id) { now = null; paint(); return; }
    try { now = await app.api(`${project(app.state.id)}/images/settings`); failed = null; } catch (error) { failed = error; }
    paint();
  }

  function paint() {
    if (failed) { fill(card, errorCallout(failed, "그림과 표 설정을 불러오지 못했습니다."), btn("다시 시도", load, { attrs: { "data-key": "dc-retry" } })); return; }
    if (!app.state.id) { fill(card, h("p", { class: "help" }, "프로젝트를 열면 그림과 표 설정이 보입니다.")); return; }
    if (!now) { fill(card, skeleton()); return; }
    const c = now.counts, d = now.disk, set = now.settings;
    const problem = h("div");
    const keep = h("fieldset", { class: "stack dc-keep" }, h("legend", null, "저장 방식"),
      KEEPS.map(([value, word]) => h("label", { class: "check" },
        h("input", { type: "radio", name: "dc-keep", value, checked: set.keep === value, "data-key": `dc-keep-${value}` }),
        h("span", null, word))),
      h("p", { class: "help" }, THUMBS_ONLY));
    const fields = CAPS.map(([key, label, unit, scale]) => {
      const [low, high] = now.ranges[key] || [0, Infinity];
      const id = `dc-cap-${key}`;
      const input = h("input", { type: "number", id, class: "num", inputmode: "decimal", step: "any",
        min: scaled(low, scale), max: scaled(high, scale), value: scaled(set[key], scale), "data-key": id,
        "aria-describedby": `${id}-hint` });
      return { key, label, scale, low, high, input,
        node: h("div", { class: "field dc-cap" }, h("label", { for: id }, label),
          h("div", { class: "row" }, input, h("span", { class: "help" }, unit)),
          h("p", { class: "help", id: `${id}-hint` }, `${scaled(low, scale)}~${scaled(high, scale)} ${unit}`)) };
    });
    const save = async (button) => {
      fill(problem);
      const body = { keep: keep.querySelector("input:checked")?.value || set.keep };
      const wrong = [];
      for (const f of fields) {
        const value = Math.round(Number(f.input.value) * f.scale);
        const bad = f.input.value.trim() === "" || !Number.isFinite(value) || value < f.low || value > f.high;
        f.input.setAttribute("aria-invalid", String(bad));
        if (bad) wrong.push(f.label); else body[f.key] = value;
      }
      if (wrong.length) {
        fill(problem, callout("crit", h("p", null, `범위를 벗어난 값이 있습니다: ${wrong.join(", ")}`)));
        fields.find((f) => f.input.getAttribute("aria-invalid") === "true")?.input.focus();
        return;
      }
      button.disabled = true;
      try {
        now = await app.api(`${project(app.state.id)}/images/settings`, "PUT", body);
        toast(now.note || "저장했습니다.");
        paint();
      } catch (error) {
        fill(problem, errorCallout(error, "저장하지 못했습니다."));
      } finally { button.disabled = false; }
    };
    const rebuild = async () => {
      const yes = await confirmDialog({ title: "그림과 표 다시 만들기",
        text: "모든 문서에서 그림과 표를 처음부터 다시 꺼냅니다. 다음 동기화가 오래 걸릴 수 있습니다. 모델은 부르지 않습니다.",
        ok: "다시 만들기" });
      if (!yes) return;
      try {
        const got = await app.api(`${project(app.state.id)}/images/rebuild`, "POST", {});
        toast(got.note, { ms: 8000 });
      } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
    };
    const where = absolute(now.folder) ? now.folder : `프로젝트 폴더 안 ${now.folder}`;
    fill(card,
      h("p", null, h("strong", null, "켜져 있습니다. "), LISTED),
      h("p", { "data-key": "dc-counts" }, `그림 ${num(c.pictures)}장 · 표 ${num(c.tables)}개 · 차트 ${num(c.charts)}개`),
      h("p", { class: "help" }, `장식으로 뺀 그림 ${num(c.decorations)}장`
        + (c.skipped ? ` · 한도를 넘어 건너뛴 그림 ${num(c.skipped)}장` : "")),
      h("dl", { class: "img-where", "data-key": "dc-disk" },
        h("dt", null, "원본"), h("dd", { class: "num" }, bytes(d.originals)),
        h("dt", null, "작은 그림"), h("dd", { class: "num" }, bytes(d.thumbs)),
        h("dt", null, "읽은 내용"), h("dd", { class: "num" }, bytes(d.readings)),
        h("dt", null, "합계"), h("dd", { class: "num" }, bytes(d.total)),
        h("dt", null, "저장 위치"), h("dd", { class: "mono", translate: "no" }, where)),
      now.backup_warning && callout("warn", h("p", null, `백업에 이 그림들이 들어가 백업 파일이 ${bytes(d.total)}쯤 커집니다.`)),
      keep,
      h("div", { class: "dc-caps" }, fields.map((f) => f.node)),
      problem,
      h("div", { class: "row" },
        btn("저장", (e) => save(e.currentTarget), { kind: "primary", attrs: { "data-key": "dc-save" } }),
        btn("다시 만들기…", rebuild, { attrs: { "data-key": "dc-rebuild", "aria-haspopup": "dialog" } })),
      h("p", { class: "help" }, "바꾼 값은 다음 동기화부터 적용됩니다. 문서 속 그림과 표는 자료 화면의 ‘문서 속 그림과 표’에서 봅니다."));
  }

  return { load };
}

// --- the browser of the 자료 screen ------------------------------------------------------------------------

const docName = (path) => String(path || "").replace(/#tables$/, "").split(/[\\/]/).pop();
const pageWord = (item) => (item.page ? (item.origin === "slide" ? `슬라이드 ${num(item.page)}` : `p.${num(item.page)}`) : "");
const thumbUrl = (item) => `${project()}/images/${item.sha}/thumb?source=${enc(item.source)}`;
const originalUrl = (item) => `${project()}/images/${item.sha}/file?source=${enc(item.source)}`;
const picName = (item) => item.caption || item.label || `${docName(item.path)}의 그림`;
const tableName = (item) => item.caption || item.heading || item.locator || `표 ${num(item.id)}`;
const query = (params) => Object.entries(params).filter(([, v]) => v !== "" && v !== null && v !== undefined)
  .map(([k, v]) => `${k}=${enc(v)}`).join("&");

// Opens a document in the 파일 screen (where every source file is shown); `#tables` is a name of search evidence.
const openDocument = (source, path) => {
  if (!shell) return;
  shell.go("files", shell.state.id, { source, path: String(path || "").replace(/#tables$/, "") });
};

const blank = () => ({ id: "", tab: "pictures",
  pics: { filter: { source: "", origin: "", size: "", text: "", q: "" }, items: [], total: 0, error: null, loaded: false },
  tables: { filter: { source: "", kind: "", q: "" }, items: [], total: 0, error: null, loaded: false } });
let view = blank();

export function openCatalog(app, { source = null, tab = null } = {}) {
  if (view.id !== app.state.id) view = blank();
  view.id = app.state.id;
  if (tab) view.tab = tab;
  if (source !== null) {
    for (const part of [view.pics, view.tables]) {
      if (part.filter.source !== source) { part.filter.source = source; part.loaded = false; }
    }
  }
  const panel = h("div", { class: "stack dc-panel", id: "dc-panel", role: "tabpanel" });
  const tabs = h("div", { class: "dc-tabs", role: "tablist", "aria-label": "보기" },
    [["pictures", "그림"], ["tables", "표"]].map(([value, word]) => h("button", { type: "button", role: "tab",
      id: `dc-tab-${value}`, "aria-controls": "dc-panel", "data-key": `dc-tab-${value}`,
      onclick: () => { view.tab = value; paintTabs(); },
      onkeydown: (e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        view.tab = view.tab === "pictures" ? "tables" : "pictures";
        paintTabs();
        tabs.querySelector(`[data-key="dc-tab-${view.tab}"]`).focus();
      } }, word)));
  const paintTabs = () => {
    for (const button of tabs.querySelectorAll("[role=tab]")) {
      const on = button.id === `dc-tab-${view.tab}`;
      button.setAttribute("aria-selected", String(on));
      button.tabIndex = on ? 0 : -1;
    }
    panel.setAttribute("aria-labelledby", `dc-tab-${view.tab}`);
    (view.tab === "pictures" ? picturesPanel : tablesPanel)(app, panel);
  };
  const dialog = openDialog({ title: "문서 속 그림과 표", wide: true, cls: "dc-wide", body: h("div", { class: "stack" }, tabs, panel),
    footer: btn("닫기", () => dialog.close(), { attrs: { "data-key": "dc-close" } }) });
  paintTabs();
}

const sourceSelect = (app, filter, key, changed) => h("select", { "aria-label": "자료", "data-key": key,
  onchange: (e) => { filter.source = e.target.value; changed(); } },
h("option", { value: "", selected: !filter.source }, "모든 자료"),
(app.state.project?.sources || []).map((s) => h("option", { value: s.name, selected: filter.source === s.name }, shownName(s.name))));

const choice = (label, key, options, value, onchange) => h("select", { "aria-label": label, "data-key": key,
  onchange: (e) => onchange(e.target.value) },
options.map(([v, word]) => h("option", { value: v, selected: value === v }, word)));

// A search field that asks after a pause; the field itself is never rebuilt while typing (IME keeps its syllable).
function debounced(label, key, value, onchange) {
  let timer = null;
  return searchBox({ label, placeholder: label, value, key, attrs: { maxlength: "100" },
    oninput: (next) => { clearTimeout(timer); timer = setTimeout(() => onchange(next.trim()), DEBOUNCE_MS); } });
}

// One list: the filter row stays, the results below are repainted. `part` is view.pics or view.tables.
function listPanel(app, panel, part, { route, filters, results, word }) {
  const box = h("div", { class: "stack", "aria-live": "polite" });
  let turn = 0;
  const load = async (more = false) => {
    const mine = ++turn;
    if (!more) { part.items = []; part.total = 0; fill(box, skeleton()); }
    try {
      const got = await shell.api(`${project()}${route}?${query({ ...part.filter, offset: more ? part.items.length : 0, limit: PAGE })}`);
      if (mine !== turn) return;
      part.items = more ? part.items.concat(got.items) : got.items;
      part.total = got.total;
      part.origins = got.origins || part.origins;
      part.error = null;
    } catch (error) {
      if (mine !== turn) return;
      part.error = error;
    }
    part.loaded = true;
    paint();
  };
  const changed = () => load(false);
  const paint = () => {
    if (part.error) { fill(box, errorCallout(part.error, `${word.obj} 불러오지 못했습니다.`)); return; }
    const filtered = Object.values(part.filter).some(Boolean);
    if (!part.items.length) {
      fill(box, h("p", { class: "help", role: "status" }, filtered ? `조건에 맞는 ${word.subj} 없습니다.`
        : `문서 속 ${word.subj} 아직 없습니다. 동기화하면 여기에 나타납니다.`));
      return;
    }
    const left = part.total - part.items.length;
    fill(box, h("p", { class: "help num", role: "status" }, `${num(part.total)}개 중 ${num(part.items.length)}개`),
      results(part.items),
      left > 0 && btn("더 보기", (e) => { e.currentTarget.disabled = true; load(true); },
        { kind: "small", attrs: { "data-key": `dc-more-${route.replace(/\W+/g, "-")}` } }));
  };
  fill(panel, h("div", { class: "row dc-filters" }, filters(changed)), box);
  if (part.loaded) paint(); else load(false);
}

function picturesPanel(app, panel) {
  const part = view.pics, f = part.filter;
  listPanel(app, panel, part, { route: "/images/catalog", word: { obj: "그림을", subj: "그림이" },
    filters: (changed) => [sourceSelect(app, f, "dc-pic-source", changed),
      choice("종류", "dc-pic-origin", [["", "모든 종류"], ...Object.entries(part.origins || ORIGINS)], f.origin, (v) => { f.origin = v; changed(); }),
      choice("크기", "dc-pic-size", [["", "모든 크기"], ...SIZES], f.size, (v) => { f.size = v; changed(); }),
      choice("글자", "dc-pic-text", [["", "글자 상관없음"], ["yes", "글자 있음"], ["no", "글자 없음"]], f.text, (v) => { f.text = v; changed(); }),
      debounced("그림 검색", "dc-pic-q", f.q, (v) => { if (v !== f.q) { f.q = v; changed(); } })],
    results: (items) => h("ul", { class: "dc-grid" }, items.map((item) => h("li", null, tile(app, item)))) });
}

function placeholder(item) {
  return h("span", { class: "dc-none", "aria-hidden": "true" }, String(item.format || "그림").toUpperCase());
}

function tile(app, item) {
  const art = item.thumb ? h("img", { class: "dc-thumb", src: thumbUrl(item), alt: picName(item), loading: "lazy",
    onerror: (e) => e.currentTarget.replaceWith(placeholder(item), h("span", { class: "sr" }, picName(item))) }) : placeholder(item);
  return h("button", { type: "button", class: "dc-tile", "data-key": `dc-pic-${item.source}-${item.sha}`, "aria-haspopup": "dialog",
    onclick: () => openCatalogPicture(app, item) },
  art,
  !item.thumb && h("span", { class: "sr" }, picName(item)),
  h("span", { class: "dc-doc" }, docName(item.path)),
  h("span", { class: "dc-meta num" }, [pageWord(item), item.places > 1 && `${num(item.places)}곳에 쓰임`].filter(Boolean).join(" · ")));
}

function openCatalogPicture(app, item) {
  const back = () => openCatalog(app);
  const thumb = () => (item.thumb ? h("img", { class: "pic-full", src: thumbUrl(item), alt: picName(item) })
    : h("p", { class: "help" }, "이 형식은 화면에 보여 줄 수 없습니다."));
  const art = item.shown ? h("img", { class: "pic-full", src: originalUrl(item), alt: picName(item),
    onerror: (e) => e.currentTarget.replaceWith(thumb()) }) : thumb();
  const dialog = openDialog({ title: picName(item), wide: true, cls: "dc-wide",
    body: h("div", { class: "stack" }, art,  // the caption is the title
      h("dl", { class: "img-where" },
        h("dt", null, "문서"), h("dd", { class: "mono", translate: "no" }, `${shownName(item.source)}/${item.path}`),
        pageWord(item) && [h("dt", null, "위치"), h("dd", null, pageWord(item))],
        item.width > 0 && item.height > 0 && [h("dt", null, "크기"), h("dd", { class: "num" }, `${num(item.width)} × ${num(item.height)}`)],
        h("dt", null, "형식"), h("dd", null, String(item.format || "").toUpperCase() + (item.bytes ? ` · ${bytes(item.bytes)}` : "")),
        item.places > 1 && [h("dt", null, "쓰인 곳"), h("dd", null, `${num(item.places)}곳`)]),
      !item.shown && h("p", { class: "help" }, "원본은 이 형식이라 화면에 보여 줄 수 없어 작은 그림을 보여 줍니다.")),
    footer: [btn("목록으로", back, { kind: "quiet", glyph: "left", attrs: { "data-key": "dc-pic-back" } }),
      btn("그림 읽기 정보", () => openPicture({ image: item.sha, source: item.source }, null, picName(item)),
        { attrs: { "data-key": "dc-pic-info", "aria-haspopup": "dialog" } }),
      btn("원본 문서 열기", () => { dialog.close(); openDocument(item.source, item.path); },
        { kind: "primary", attrs: { "data-key": "dc-pic-open" } })] });
}

function tablesPanel(app, panel) {
  const part = view.tables, f = part.filter;
  listPanel(app, panel, part, { route: "/doc-tables", word: { obj: "표를", subj: "표가" },
    filters: (changed) => [sourceSelect(app, f, "dc-tab-source", changed),
      choice("종류", "dc-tab-kind", [["", "표와 차트"], ["table", "표"], ["chart", "차트"]], f.kind, (v) => { f.kind = v; changed(); }),
      debounced("표 검색", "dc-tab-q", f.q, (v) => { if (v !== f.q) { f.q = v; changed(); } })],
    results: (items) => h("ul", { class: "dc-tables" }, items.map((item) => h("li", null,
      h("button", { type: "button", class: "dc-trow", "data-key": `dc-table-${item.source}-${item.path}-${item.id}`, "aria-haspopup": "dialog",
        onclick: () => openTable(item, { back: () => openCatalog(app) }) },
      h("span", { class: "dc-tname" }, tableName(item)),
      h("span", { class: "dc-meta num" }, [docName(item.path), pageWord(item), `${num(item.n_rows)}행 × ${num(item.n_cols)}열`].filter(Boolean).join(" · ")),
      item.kind === "chart" && h("span", { class: "chip" }, "차트"),
      item.truncated && h("span", { class: "chip warn" }, "잘림"))))) });
}

// A table of a document, large: `ref` is {source, path, id}. `back` returns to the list it came from; `openDoc`
// shows the document (the 파일 screen by default; the 근거 panel passes the source panel beside the answer).
export async function openTable(ref, { back = null, openDoc = openDocument } = {}) {
  const box = h("div", { class: "stack" }, skeleton());
  const opener = () => { dialog.close(); openDoc(ref.source, String(ref.path || "").replace(/#tables$/, "")); };
  const dialog = openDialog({ title: tableName(ref), wide: true, cls: "dc-wide", body: box,
    footer: [back && btn("목록으로", back, { kind: "quiet", glyph: "left", attrs: { "data-key": "dc-table-back" } }),
      btn("원본 문서 열기", opener, { kind: "primary", attrs: { "data-key": "dc-table-open" } })] });
  let got;
  try {
    got = await shell.api(`${project()}/doc-tables/rows?${query({ source: ref.source, path: ref.path, id: ref.id })}`);
  } catch (error) {
    fill(box, errorCallout(error, "표를 불러오지 못했습니다."));
    return;
  }
  const width = Math.max(got.header.length, got.n_cols || 0, ...got.rows.map((r) => r.length), 1);
  const columns = Array.from({ length: width }, (_, i) => String(got.header[i] ?? "").trim() || `열 ${i + 1}`);
  const rows = got.rows.slice(0, 500).map((r) => columns.map((_, i) => r[i] ?? null));
  fill(box,
    h("p", { class: "help" }, [`${shownName(got.source)}/${got.path}`, pageWord(got), got.heading,
      `${num(got.n_rows)}행 × ${num(got.n_cols)}열`].filter(Boolean).join(" · ")),
    got.caption && got.caption !== tableName(ref) && h("p", { lang: "ko" }, got.caption),
    dataTable({ columns, rows }, { label: `${tableName(got)} 내용`, key: "dc-table-rows", footer: false }),
    got.n_rows > rows.length && h("p", { class: "help", role: "status" }, `처음 ${num(rows.length)}행만 보입니다 (전체 ${num(got.n_rows)}행).`),
    got.truncated && h("p", { class: "help" }, "문서에서 꺼낼 때 잘린 표입니다. 전체는 원본 문서에서 보세요.")
  );
}
